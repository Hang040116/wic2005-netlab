#!/usr/bin/env python3
"""C5 demonstration on the stand-in: measurements, the curveball, and the guarded auto-fix.

    sudo python3 demo_c5.py design2.yaml [--out evidence/c5]

Builds the stand-in, starts the controller API (Week 7's labapi.py) and some tenant traffic,
then runs the monitor with the auto-fix through these phases, one after another:

  1 baseline          everything healthy
  2 api-refusing      the controller API behind the guard refuses 90% of requests (curveball):
                      do the tenants' services stay online, and can we prove whose?
  3 building-refuses  Building's own service answers 503 (an application fault):
                      the auto-fix must NOT touch the network (limit L2)
  4 primary-grey      the SW1-SW2 link silently drops everything but stays up:
                      the auto-fix confirms, moves to the backup, verifies (L2, L3, L4)
  5 primary-repaired  the link is fixed: after enough healthy rounds, fail back (L6)
  6 both-paths-bad    primary and backup both failing: no safe change, alert only (L3)
  7 bad-backup        SW3 silently stops forwarding, then the primary fails again: the backup
                      looks healthy, the auto-fix moves, the tenants don't recover, so it puts
                      the old path back and freezes for a person (L4, L7)

Writes monitor.jsonl, autofix.jsonl, dashboard.html and run.txt to --out.
"""
import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import standin  # noqa: E402
from autofix import AutoFix, Limits  # noqa: E402
from monitor import Monitor, add_event, render_html, text_view  # noqa: E402
from netadapter import MininetAdapter  # noqa: E402
from security import api_guard  # noqa: E402

LABAPI = os.path.join(HERE, "..", "week7", "labapi.py")
GUARD = os.path.join(HERE, "security", "api_guard.py")


def link_drop(net, a, b, on=True):
    """Fault injection for the demo only: make the a-b link lose every packet while staying up."""
    for x, y in ((a, b), (b, a)):
        op = "-I" if on else "-D"
        for chain, d in (("INPUT", "-i"), ("OUTPUT", "-o"), ("FORWARD", "-i"), ("FORWARD", "-o")):
            net.get(x).cmd(f"iptables {op} {chain} {d} {x}-{y} -j DROP 2>/dev/null")


def chaos(api, errors_503):
    req = urllib.request.Request(api + "/api/v1/lab/chaos", method="PATCH",
                                 data=json.dumps({"errors_503": errors_503}).encode(),
                                 headers={"Content-Type": "application/json"})
    return urllib.request.urlopen(req, timeout=2).read().decode()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("design")
    ap.add_argument("--out", default=os.path.join(HERE, "evidence", "c5"))
    ap.add_argument("--interval", type=float, default=2.0)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    for f in ("monitor.jsonl", "autofix.jsonl", "run.txt", "guard-audit.jsonl"):
        p = os.path.join(a.out, f)
        if os.path.exists(p):
            os.remove(p)
    spec = standin.load(a.design)
    upstream = spec["controller_api"]["upstream"]
    port = spec["controller_api"]["url"].rsplit(":", 1)[1].strip("/")
    log = open(os.path.join(a.out, "run.txt"), "w")

    def say(msg):
        print(msg, flush=True)
        log.write(msg + "\n")
        log.flush()

    # The controller API (labapi.py) behind the C6 guard. The guard does the rate limiting, so
    # labapi's own per-token limit is raised out of the way. The monitor gets a read-only token.
    up_port = upstream.rsplit(":", 1)[1].strip("/")
    api = subprocess.Popen([sys.executable, LABAPI, "--id", "3186", "--port", up_port, "--rate", "100"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    tokens = os.path.join(HERE, "state", "demo-tokens.json")
    os.environ["MON_API_TOKEN"] = api_guard.issue(tokens, "monitor", "read", rate=5, burst=10, ttl=3600)
    guard = subprocess.Popen([sys.executable, GUARD, "serve", "--tokens", tokens, "--upstream", upstream,
                              "--port", port, "--audit", os.path.join(a.out, "guard-audit.jsonl")],
                             env={**os.environ, "GW_UPSTREAM_USER": "viewer", "GW_UPSTREAM_PASS": "viewer-pass"},
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    net = standin.build(spec)
    try:
        time.sleep(1.5)
        # Different amounts of traffic per tenant, so the per-tenant graph tells them apart.
        net.get("su10").cmd("ping -q -i 0.1 -s 1200 10.80.10.50 >/dev/null 2>&1 &")
        net.get("rs10").cmd("ping -q -i 0.25 -s 400 10.80.10.50 >/dev/null 2>&1 &")
        say(standin.describe(spec))

        ad = MininetAdapter(net)
        mon = Monitor(spec, ad)
        fixer = AutoFix(spec, ad, Limits(), log_path=os.path.join(a.out, "autofix.jsonl"))
        history, events = [], []
        jl = open(os.path.join(a.out, "monitor.jsonl"), "w")
        html = os.path.join(a.out, "dashboard.html")

        def rounds(phase, n, until=None):
            say(f"\n===== phase: {phase} =====")
            for _ in range(n):
                t0 = time.time()
                snap = mon.collect()
                snap["phase"] = phase
                fix = fixer.step(snap)
                snap["autofix"] = fix
                add_event(events, snap, fix)
                history.append(snap)
                jl.write(json.dumps(snap) + "\n")
                jl.flush()
                render_html(history, events, html)
                say(text_view(snap, fix))
                if until and until(snap, fix):
                    break
                time.sleep(max(0, a.interval - (time.time() - t0)))

        rounds("1 baseline", 5)

        say("\n>>> controller API set to refuse 90% of requests (labapi chaos errors_503=0.9)")
        chaos(upstream, 0.9)
        rounds("2 api-refusing", 5)
        chaos(upstream, 0.0)

        say("\n>>> Building's service set to answer 503 (touch /tmp/refuse-building)")
        open("/tmp/refuse-building", "w").close()
        rounds("3 building-refuses", 4)
        os.remove("/tmp/refuse-building")

        say("\n>>> grey failure: the SW1-SW2 link drops every packet but stays up")
        link_drop(net, "sw1", "sw2", True)
        rounds("4 primary-grey", 12, until=lambda s, f: f["decision"] == "verified")
        rounds("4 primary-grey", 3)

        say("\n>>> SW1-SW2 link repaired")
        link_drop(net, "sw1", "sw2", False)
        rounds("5 primary-repaired", 16, until=lambda s, f: f["decision"] == "verified")
        rounds("5 primary-repaired", 2)

        say("\n>>> primary AND backup both failing (SW1-SW2 and SW1-SW3)")
        link_drop(net, "sw1", "sw2", True)
        link_drop(net, "sw1", "sw3", True)
        rounds("6 both-paths-bad", 5)
        link_drop(net, "sw1", "sw2", False)
        link_drop(net, "sw1", "sw3", False)
        rounds("6 both-paths-bad", 2)

        say("\n>>> SW3 silently stops forwarding (its links still answer), then the primary fails again")
        net.get("sw3").cmd("sysctl -qw net.ipv4.ip_forward=0")
        link_drop(net, "sw1", "sw2", True)
        rounds("7 bad-backup", 14, until=lambda s, f: f["decision"] == "rollback")
        rounds("7 bad-backup", 3)
        jl.close()
        render_html(history, events, html, live=False)  # the saved copy doesn't refresh itself
        say(f"\nwrote {a.out}/monitor.jsonl ({len(history)} rounds), autofix.jsonl, dashboard.html")
    finally:
        net.stop()
        guard.terminate()
        api.terminate()
        log.close()


if __name__ == "__main__":
    main()
