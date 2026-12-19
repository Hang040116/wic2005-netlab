#!/usr/bin/env python3
"""C5 auto-fix: move the overlay to the backup path when the primary path silently fails,
with limits so the fix cannot make things worse.

The problem it fixes: a "grey" failure on the SW1-SW2 link. The link stays up, so the
routers keep using it, but packets are lost (a dying optic, a bad cable, a buggy line card).
Every tenant between SW1 and SW2 goes dark at once, and nothing in the network reroutes,
because as far as routing knows the link is fine.

The fix: point each VTEP's route to the other VTEP at the backup next hop (via SW3), i.e.
choose a different entry of design2.yaml's underlay.paths. When the primary has been healthy
again for a while, move back.

The limits (all in Limits below; each one is tested in tests/test_autofix.py):

  L1  Only one kind of change. The fix can only choose between the paths listed in the
      design file. It never creates paths, never touches tenant bridges, VXLAN devices,
      addresses or firewall rules, and never deletes anything.
  L2  Be sure first. It acts only after `confirm_rounds` rounds in a row in which EVERY
      tenant crossing the overlay is failing AND the current path's own check fails. One
      tenant failing, or tenants failing while the path answers, is not a path problem:
      it raises an alert and changes nothing.
  L3  Only to something healthy. It moves only to a path that answers right now.
  L4  Check the result. After a change it watches `verify_rounds` rounds; if the tenants
      have not recovered it puts the old path back (rollback) and freezes.
  L5  Don't flap. At least `cooldown_s` between changes, at most `max_changes` in
      `window_s`; when the budget is used up it freezes instead of trying again.
  L6  Move back carefully. It returns to the primary only after the primary has passed
      `failback_rounds` checks in a row; the return is verified (L4) like any other change.
  L7  A human can always stop it: --dry-run decides and logs without changing anything, and
      while the file named by `kill_switch` exists it does nothing. A frozen auto-fix stays
      frozen until a person restarts it.
  L8  Everything is written down: every decision, with its reason and the before/after
      routes read back from the network, goes to the audit log.
"""
import json
import os
import time
from dataclasses import dataclass

LOSS_BAD = 0.5


@dataclass
class Limits:
    confirm_rounds: int = 3
    verify_rounds: int = 3
    failback_rounds: int = 5
    cooldown_s: float = 20.0
    max_changes: int = 3
    window_s: float = 3600.0
    kill_switch: str = "/tmp/autofix-disabled"


class Decider:
    """The decision logic, with no network access: snapshot in, decision out.

    A snapshot is what monitor.Monitor.collect() returns. A decision is a dict:
      {"decision": ok|watching|alert|failover|failback|verified|rollback|frozen|held,
       "reason": str, "target": path name or None}
    """

    def __init__(self, paths, limits=None):
        self.paths = list(paths)              # preference order: first is the primary
        self.primary = self.paths[0]
        self.L = limits or Limits()
        self.bad_streak = 0
        self.primary_ok_streak = 0
        self.changes = []                     # times of changes made (rollbacks included)
        self.verifying = None                 # {"from", "to", "rounds"}
        self.frozen = None                    # reason

    # --- helpers
    def _budget(self, now):
        recent = [t for t in self.changes if now - t < self.L.window_s]
        if self.changes and now - self.changes[-1] < self.L.cooldown_s:
            return f"cooldown: last change {now - self.changes[-1]:.0f}s ago (< {self.L.cooldown_s:.0f}s)"
        if len(recent) >= self.L.max_changes:
            return f"budget used: {len(recent)} changes in the last {self.L.window_s:.0f}s (max {self.L.max_changes})"
        return None

    @staticmethod
    def tenants_failing(snap):
        return sorted(n for n, t in snap["tenants"].items() if t["loss"] >= LOSS_BAD)

    def decide(self, snap, now=None):
        now = snap["t"] if now is None else now
        u = snap["underlay"]
        current, ok = u["path"], u["path_ok"]
        failing = self.tenants_failing(snap)
        all_failing = bool(snap["tenants"]) and len(failing) == len(snap["tenants"])
        self.primary_ok_streak = self.primary_ok_streak + 1 if ok.get(self.primary) else 0

        if self.frozen:
            return {"decision": "frozen", "reason": self.frozen, "target": None}

        # L4: a change is being checked
        if self.verifying:
            v = self.verifying
            v["rounds"] += 1
            if not failing and current == v["to"]:
                self.verifying = None
                self.bad_streak = 0
                return {"decision": "verified", "target": None,
                        "reason": f"all tenants recovered on {v['to']} after {v['rounds']} round(s)"}
            if v["rounds"] >= self.L.verify_rounds:
                self.verifying = None
                self.changes.append(now)
                self.frozen = (f"change {v['from']}->{v['to']} did not help ({', '.join(failing) or 'path mismatch'}); "
                               f"rolled back to {v['from']}; needs a person")
                return {"decision": "rollback", "target": v["from"],
                        "reason": f"tenants still failing on {v['to']} after {v['rounds']} round(s): {', '.join(failing)}"}
            return {"decision": "watching", "target": None,
                    "reason": f"checking change to {v['to']} ({v['rounds']}/{self.L.verify_rounds})"}

        if current not in self.paths:
            return {"decision": "alert", "target": None,
                    "reason": f"VTEPs disagree or use an unknown path ({u['per_vtep']}): not touching it"}

        # L6: on a backup, go home once the primary has been healthy long enough
        if current != self.primary:
            if self.primary_ok_streak >= self.L.failback_rounds:
                why = self._budget(now)
                if why:
                    return {"decision": "held", "target": None, "reason": f"would fail back, but {why}"}
                return self._change(current, self.primary, now,
                                    f"primary healthy for {self.primary_ok_streak} rounds in a row")
            if failing:
                return {"decision": "alert", "target": None,
                        "reason": f"on {current}; failing: {', '.join(failing)}; primary not yet healthy"}
            return {"decision": "ok", "target": None,
                    "reason": f"on {current}; primary healthy {self.primary_ok_streak}/{self.L.failback_rounds}"}

        # on the primary
        if not failing:
            self.bad_streak = 0
            wrong = sorted(n for n, t in snap["tenants"].items()
                           if t.get("service", {}).get("state") == "WRONG_TENANT")
            if wrong:  # another tenant's server answered: isolation is broken; a person must look
                return {"decision": "alert", "target": None,
                        "reason": f"ISOLATION: another tenant's server answered for {', '.join(wrong)}; no automatic change"}
            refusing = sorted(n for n, t in snap["tenants"].items()
                              if t.get("service", {}).get("state") not in (None, "ONLINE"))
            if refusing:  # L2: the network delivers, the application doesn't: not ours to fix
                return {"decision": "alert", "target": None,
                        "reason": f"service of {', '.join(refusing)} not online but its network is reachable: "
                                  f"application fault, no network change"}
            return {"decision": "ok", "target": None, "reason": "all tenants reachable on the primary path"}
        if not all_failing:  # L2: one tenant's problem is not a path problem
            self.bad_streak = 0
            return {"decision": "alert", "target": None,
                    "reason": f"only {', '.join(failing)} failing; other tenants fine on the same path: "
                              f"not a path fault, no automatic change"}
        if ok.get(current):  # L2: everything is down but the path answers
            self.bad_streak = 0
            return {"decision": "alert", "target": None,
                    "reason": "every tenant failing but the primary path answers: not a path fault, no automatic change"}
        self.bad_streak += 1
        if self.bad_streak < self.L.confirm_rounds:
            return {"decision": "watching", "target": None,
                    "reason": f"every tenant failing and primary path failing ({self.bad_streak}/{self.L.confirm_rounds})"}
        target = next((p for p in self.paths if p != current and ok.get(p)), None)
        if target is None:  # L3
            return {"decision": "alert", "target": None, "reason": "primary failing and no other path answers: no safe change"}
        why = self._budget(now)  # L5
        if why:
            if "budget" in why:
                self.frozen = f"{why}: stopped making changes; needs a person"
                return {"decision": "frozen", "target": None, "reason": self.frozen}
            return {"decision": "held", "target": None, "reason": why}
        return self._change(current, target, now,
                            f"every tenant failing for {self.bad_streak} rounds, primary failing, {target} answers")

    def _change(self, frm, to, now, reason):
        self.changes.append(now)
        self.verifying = {"from": frm, "to": to, "rounds": 0}
        self.bad_streak = 0
        return {"decision": "failover" if to != self.primary else "failback", "target": to, "reason": reason}


class AutoFix:
    """Decider + the one action it may take, applied through the network adapter."""

    def __init__(self, spec, adapter, limits=None, dry_run=False, log_path=None):
        self.spec, self.a = spec, adapter
        self.paths = spec["underlay"]["paths"]
        self.vteps = {sw: v["vtep"] for sw, v in spec["underlay"]["switches"].items() if v and v.get("vtep")}
        self.d = Decider(self.paths, limits)
        self.dry_run = dry_run
        self.log_path = log_path

    def routes_now(self):
        return {sw: self.a.route_nexthop(sw, ip) for sw in self.vteps
                for other, ip in self.vteps.items() if other != sw}

    def apply(self, target):
        """Point every VTEP's route to the other VTEP at `target`'s next hop; read it back."""
        before = self.routes_now()
        for sw, nh in self.paths[target].items():
            for other, ip in self.vteps.items():
                if other != sw:
                    self.a.set_route(sw, ip, nh)
        after = self.routes_now()
        ok = all(after.get(sw) == nh for sw, nh in self.paths[target].items())
        return before, after, ok

    def step(self, snap):
        if os.path.exists(self.d.L.kill_switch):  # L7
            out = {"decision": "held", "target": None, "reason": f"kill switch {self.d.L.kill_switch} present"}
            self._log(snap, out)
            return out
        out = self.d.decide(snap)
        if out["target"]:
            if self.dry_run:
                out["applied"] = False
                out["reason"] += " [dry run: nothing changed]"
                # Nothing changed, so there is nothing to verify and no budget was spent.
                self.d.verifying = None
                if out["decision"] in ("failover", "failback") and self.d.changes:
                    self.d.changes.pop()
            else:
                before, after, ok = self.apply(out["target"])
                out.update(applied=True, routes_before=before, routes_after=after)
                if not ok:  # the network did not take the change: put it back and stop
                    prev = snap["underlay"]["path"]
                    self.apply(prev)
                    self.d.verifying = None
                    self.d.frozen = f"routes read back {after}, not {self.paths[out['target']]}: restored {prev}"
                    out["decision"], out["reason"] = "frozen", self.d.frozen
        self._log(snap, out)
        return out

    def _log(self, snap, out):  # L8
        if self.log_path and out["decision"] not in ("ok",):
            with open(self.log_path, "a") as f:
                f.write(json.dumps({"time": snap["time"], "round": snap["round"], **out}) + "\n")


if __name__ == "__main__":
    print(__doc__)
    print("autofix runs inside the monitor:  sudo python3 monitor.py design2.yaml --autofix [--dry-run]")
