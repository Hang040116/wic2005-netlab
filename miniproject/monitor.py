#!/usr/bin/env python3
"""C5 monitoring: measure the running network per tenant, show it, and (optionally) let the
guarded auto-fix act on what it sees.

    sudo python3 monitor.py design2.yaml                      # watch the stand-in (in another terminal)
    sudo python3 monitor.py design2.yaml --autofix            # ... and let autofix.py act
    sudo python3 monitor.py design2.yaml --exec "docker exec {node}"   # a different network (C2)
    python3 monitor.py --render evidence/monitor.jsonl --html report.html   # redraw a past run

Every round it takes these measurements from the running network:

  1. Tenant reachability: loss and round-trip time from each tenant's host on one VTEP to its
     host on the other, measured INSIDE the tenant (so 10.80.10.50 means Startup's .50 when
     probed from su10 and Research's .50 when probed from rs10). The MAC that answered is
     recorded: its middle bytes are the VNI, which proves which tenant replied.
  2. Tenant service: an HTTP GET to the tenant's service. The reply names its tenant, so the
     monitor can tell ONLINE (right tenant answered), REFUSING (the server answered with an
     error: the network is fine, the application isn't), UNREACHABLE (no answer) and
     WRONG TENANT (another tenant's server answered: an isolation failure).
  3. Traffic per tenant: bytes/s through each tenant's VXLAN device on each VTEP.
  4. The underlay: which path each VTEP's route to the other VTEP uses, whether each allowed
     path answers (each VTEP pings its next hop on it), and bytes/s on every underlay link.
  5. The controller's REST API: how many of a few read-only requests it answered.

Each round is one JSON line in --out and redraws --html (a self-refreshing dashboard).
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from netadapter import adapter_from_args  # noqa: E402

LOSS_BAD = 0.5  # a probe that loses at least half its packets counts as failing


def load(path):
    with open(path) as f:
        return yaml.safe_load(f)


def vteps(spec):
    return {sw: v["vtep"] for sw, v in spec["underlay"]["switches"].items() if v and v.get("vtep")}


def tenant_pairs(t):
    """(source host, [(destination host, ip)]): first host on the first VTEP probes the others
    that sit on a different VTEP, so every probe crosses the overlay."""
    hosts = sorted(t["hosts"].items(), key=lambda kv: (kv[1][0], kv[0]))
    src, (src_sw, _) = hosts[0][0], hosts[0][1]
    return src, [(h, ip) for h, (sw, ip) in hosts if sw != src_sw]


def vni_from_mac(mac):
    """02:VV:VV:VV:00:XX -> VNI (see standin.mac_for)."""
    try:
        b = mac.split(":")
        return int(b[1] + b[2] + b[3], 16)
    except (AttributeError, IndexError, ValueError):
        return None


def underlay_ifaces(spec):
    out = {}
    for a, _, b, _ in spec["underlay"]["links"]:
        out.setdefault(a, []).append(f"{a}-{b}")
        out.setdefault(b, []).append(f"{b}-{a}")
    return out


class ApiProbe:
    """Read-only probe of the controller API (C6: least privilege). Credentials come from the
    environment, never from a file in the repo."""

    def __init__(self, cfg, tries=3, timeout=1.0):
        self.base = cfg["url"].rstrip("/")
        self.path = cfg.get("health_path", "/")
        self.tries, self.timeout = tries, timeout
        # Preferred: a read-only token issued by security/api_guard.py (MON_API_TOKEN).
        # Fallback, for the controller API without the guard: a read-only account.
        self.user = os.environ.get("MON_API_USER")
        self.password = os.environ.get("MON_API_PASS")
        self.token = os.environ.get("MON_API_TOKEN")
        self.fixed_token = bool(self.token)

    def _req(self, method, path, body=None, token=None):
        req = urllib.request.Request(self.base + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None)
        req.add_header("Content-Type", "application/json")
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()
        except Exception as e:  # connection refused, timeout ...
            return None, type(e).__name__

    def login(self):
        if not (self.user and self.password):
            return None
        code, body = self._req("POST", "/api/v1/auth/token", {"username": self.user, "password": self.password})
        if code == 200:
            self.token = json.loads(body)["token"]
        return code

    def measure(self):
        codes = []
        if self.token is None:
            self.login()
        for _ in range(self.tries):
            code, _ = self._req("GET", self.path, token=self.token)
            if code == 401 and self.user and not self.fixed_token:
                self.login()
                code, _ = self._req("GET", self.path, token=self.token)
            codes.append(code)
        ok = sum(1 for c in codes if c and 200 <= c < 300)
        if ok == len(codes):
            state = "OK"
        elif ok:
            state = "DEGRADED"
        elif any(codes):
            state = "REFUSING"
        else:
            state = "DOWN"
        return {"state": state, "answered_ok": ok, "of": len(codes), "codes": codes}


class Monitor:
    def __init__(self, spec, adapter, api=True):
        self.spec, self.a = spec, adapter
        self.vt = vteps(spec)
        self.api = ApiProbe(spec["controller_api"]) if api and spec.get("controller_api") else None
        self.prev = None  # (time, counters) for rates
        self.round = 0

    # ---- measurements 1 and 2: per tenant, from inside the tenant ----
    def probe_tenant(self, t):
        src, dsts = tenant_pairs(t)
        res = {"vni": t["vni"], "source": src, "targets": {}}
        for host, ip in dsts:
            p = self.a.ping(src, ip, count=3, interval=0.2, wait=1)
            mac = self.a.neighbour_mac(src, ip) if p["received"] else None
            res["targets"][host] = {**p, "ip": ip, "mac": mac, "mac_vni": vni_from_mac(mac)}
        tg = list(res["targets"].values())
        res["loss"] = max((x["loss"] for x in tg), default=1.0)
        rtts = [x["rtt_ms"] for x in tg if x["rtt_ms"] is not None]
        res["rtt_ms"] = round(sum(rtts) / len(rtts), 3) if rtts else None
        res["identity_ok"] = all(x["mac_vni"] == t["vni"] for x in tg if x["mac"])

        s = t.get("service")
        if s:
            ip = t["hosts"][s["host"]][1]
            r = self.a.http_get(src, f"http://{ip}:{s['port']}/", timeout=1.5)
            seen = None
            try:
                seen = json.loads(r["body"]).get("tenant") if r.get("body") else None
            except ValueError:
                pass
            if r.get("status") is None:
                state = "UNREACHABLE"
            elif seen and seen != t["name"]:
                state = "WRONG_TENANT"
            elif 200 <= r["status"] < 300:
                state = "ONLINE"
            else:
                state = "REFUSING"
            res["service"] = {"state": state, "http": r.get("status"), "ms": r.get("ms"),
                              "served_by": seen, "error": r.get("error")}
        return res

    # ---- measurement 4 (health part): does each allowed path answer? ----
    def probe_paths(self, sw):
        out = {}
        for name, hops in self.spec["underlay"]["paths"].items():
            if sw in hops:
                out[name] = self.a.ping(sw, hops[sw], count=2, interval=0.2, wait=1)["loss"]
        return out

    def counters(self):
        c = {}
        for sw in self.vt:
            for t in self.spec["tenants"]:
                if any(where == sw for where, _ in t["hosts"].values()):
                    c[f"{sw}/vxlan{t['vni']}"] = self.a.counters(sw, f"vxlan{t['vni']}")
        for sw, ifs in underlay_ifaces(self.spec).items():
            for i in ifs:
                c[f"{sw}/{i}"] = self.a.counters(sw, i)
        return c

    def collect(self):
        self.round += 1
        t0 = time.time()
        with ThreadPoolExecutor(max_workers=8) as ex:
            tf = {t["name"]: ex.submit(self.probe_tenant, t) for t in self.spec["tenants"]}
            pf = {sw: ex.submit(self.probe_paths, sw) for sw in self.vt}
            af = ex.submit(self.api.measure) if self.api else None
            tenants = {n: f.result() for n, f in tf.items()}
            path_loss = {sw: f.result() for sw, f in pf.items()}
            api = af.result() if af else None

        now = time.time()
        cnt = self.counters()
        rates = {}
        if self.prev:
            dt = max(now - self.prev[0], 1e-3)
            for k, v in cnt.items():
                old = self.prev[1].get(k)
                if v and old:
                    rates[k] = {"tx_Bps": round((v["tx_bytes"] - old["tx_bytes"]) / dt),
                                "rx_Bps": round((v["rx_bytes"] - old["rx_bytes"]) / dt)}
        self.prev = (now, cnt)

        for name, t in tenants.items():
            vni = t["vni"]
            t["traffic_Bps"] = sum(rates.get(f"{sw}/vxlan{vni}", {}).get("tx_Bps", 0) for sw in self.vt) if rates else None

        paths = self.spec["underlay"]["paths"]
        current = {}
        for sw, peer_sw in [(a, b) for a in self.vt for b in self.vt if a != b]:
            nh = self.a.route_nexthop(sw, self.vt[peer_sw])
            current[sw] = next((n for n, hops in paths.items() if hops.get(sw) == nh), f"unknown ({nh})")
        names = set(current.values())
        health = {n: all(path_loss[sw].get(n, 1.0) < LOSS_BAD for sw in self.vt if sw in hops)
                  for n, hops in paths.items()}
        links = {k: v for k, v in rates.items() if "/vxlan" not in k}
        return {
            "round": self.round,
            "t": round(now, 3),
            "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
            "took_s": round(now - t0, 2),
            "tenants": tenants,
            "underlay": {"path": names.pop() if len(names) == 1 else "mixed", "per_vtep": current,
                         "path_loss": path_loss, "path_ok": health, "links_Bps": links},
            "controller_api": api,
        }


def add_event(events, snap, fix):
    """Keep auto-fix decisions worth showing: not "ok"/"watching", and not a repeat of the last one."""
    if fix["decision"] in ("ok", "watching"):
        return
    if events and events[-1]["decision"] == fix["decision"] and events[-1]["reason"] == fix["reason"]:
        return
    events.append({"round": snap["round"], "t": snap["t"], **fix})


# ---------------------------------------------------------------- display
def text_view(snap, fix=None):
    u = snap["underlay"]
    lines = [f"round {snap['round']}  {snap['time']}  underlay path: {u['path'].upper()}  "
             f"(primary {'ok' if u['path_ok'].get('primary') else 'FAILING'}, "
             f"backup {'ok' if u['path_ok'].get('backup') else 'FAILING'})"]
    if snap.get("controller_api"):
        a = snap["controller_api"]
        lines.append(f"controller API: {a['state']} ({a['answered_ok']}/{a['of']} answered; codes {a['codes']})")
    lines.append(f"  {'tenant':<9} {'VNI':>5} {'loss':>5} {'rtt ms':>7}  {'service':<12} {'served by':<10} {'MAC that answered':<18} {'B/s':>7}")
    for name, t in snap["tenants"].items():
        tgt = next(iter(t["targets"].values()), {})
        s = t.get("service", {})
        lines.append(f"  {name:<9} {t['vni']:>5} {t['loss']:>5.0%} {t['rtt_ms'] if t['rtt_ms'] is not None else '-':>7}  "
                     f"{s.get('state', '-'):<12} {str(s.get('served_by') or '-'):<10} {str(tgt.get('mac') or '-'):<18} "
                     f"{t['traffic_Bps'] if t['traffic_Bps'] is not None else '-':>7}")
    if fix:
        lines.append(f"auto-fix: {fix['decision']}: {fix['reason']}")
    return "\n".join(lines)


def render_html(rounds, events, path, live=True):
    """A self-contained dashboard. The data is embedded as JSON; dashboard.js-like code below draws it."""
    with open(os.path.join(HERE, "dashboard_template.html")) as f:
        page = f.read()
    data = json.dumps({"tenants": [t for t in rounds[-1]["tenants"]] if rounds else [],
                       "rounds": rounds, "events": events, "live": live})
    page = page.replace("/*DATA*/null", data.replace("</", "<\\/"))
    if not live:
        page = page.replace('<meta http-equiv="refresh" content="2">', "")
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write(page)
    os.replace(tmp, path)


# ---------------------------------------------------------------- run loop
def run(spec, adapter, rounds=0, interval=2.0, out=None, html=None, fixer=None, on_round=None, quiet=False):
    """Measure every `interval` seconds; hand each snapshot to the fixer, if any."""
    mon = Monitor(spec, adapter)
    history, events = [], []
    n = 0
    fh = open(out, "a") if out else None
    try:
        while rounds == 0 or n < rounds:
            start = time.time()
            snap = mon.collect()
            fix = fixer.step(snap) if fixer else None
            if fix:
                snap["autofix"] = fix
                add_event(events, snap, fix)
            history.append(snap)
            history = history[-300:]
            if fh:
                fh.write(json.dumps(snap) + "\n")
                fh.flush()
            if html:
                render_html(history, events, html)
            if not quiet:
                print(text_view(snap, fix), flush=True)
            if on_round:
                on_round(snap)
            n += 1
            time.sleep(max(0.0, interval - (time.time() - start)))
    finally:
        if fh:
            fh.close()
    return history, events


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("design", nargs="?")
    ap.add_argument("--exec", dest="exec_prefix", help='how to run a command on a node, e.g. "docker exec {node}"'
                    ' (default: "mnexec -a {pid}", a running standin.py)')
    ap.add_argument("--interval", type=float, default=2.0)
    ap.add_argument("--rounds", type=int, default=0, help="stop after N rounds (0 = run until Ctrl-C)")
    ap.add_argument("--out", default=os.path.join(HERE, "state", "monitor.jsonl"))
    ap.add_argument("--html", default=os.path.join(HERE, "state", "dashboard.html"))
    ap.add_argument("--autofix", action="store_true", help="let autofix.py act (see its limits)")
    ap.add_argument("--dry-run", action="store_true", help="with --autofix: decide and log, change nothing")
    ap.add_argument("--render", metavar="JSONL", help="draw --html from a saved run, then exit")
    a = ap.parse_args()

    if a.render:
        with open(a.render) as f:
            rounds = [json.loads(l) for l in f if l.strip()]
        events = []
        for r in rounds:
            if r.get("autofix"):
                add_event(events, r, r["autofix"])
        render_html(rounds, events, a.html, live=False)
        print(f"wrote {a.html} from {len(rounds)} rounds")
        return
    if not a.design:
        ap.error("design file required")
    spec = load(a.design)
    adapter = adapter_from_args(a.exec_prefix)
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    os.makedirs(os.path.dirname(a.html) or ".", exist_ok=True)
    fixer = None
    if a.autofix:
        from autofix import AutoFix, Limits
        fixer = AutoFix(spec, adapter, Limits(), dry_run=a.dry_run,
                        log_path=os.path.join(os.path.dirname(a.out), "autofix.jsonl"))
    print(f"dashboard: {a.html}")
    try:
        run(spec, adapter, a.rounds, a.interval, a.out, a.html, fixer)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
