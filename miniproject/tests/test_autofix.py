"""Every limit of the auto-fix (autofix.py L1-L8), checked on made-up snapshots.

    python3 -m unittest discover -s tests -v       (from miniproject/)
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from autofix import AutoFix, Decider, Limits  # noqa: E402

PATHS = {"primary": {"sw1": "10.80.0.2", "sw2": "10.80.0.1"}, "backup": {"sw1": "10.80.0.6", "sw2": "10.80.0.9"}}
TENANTS = ("startup", "research", "building")


def snap(t, path="primary", down=(), primary_ok=True, backup_ok=True, service=None):
    service = service or {}
    return {
        "t": t, "round": int(t),
        "tenants": {n: {"loss": 1.0 if n in down else 0.0, "service": {"state": service.get(n, "ONLINE")}}
                    for n in TENANTS},
        "underlay": {"path": path, "per_vtep": {"sw1": path, "sw2": path},
                     "path_ok": {"primary": primary_ok, "backup": backup_ok}},
    }


def run(d, snaps):
    return [d.decide(s)["decision"] for s in snaps]


class AutoFixLimits(unittest.TestCase):
    def setUp(self):
        self.d = Decider(PATHS, Limits(confirm_rounds=3, verify_rounds=3, failback_rounds=5,
                                       cooldown_s=20, max_changes=3, window_s=3600))

    def test_healthy_does_nothing(self):
        self.assertEqual(run(self.d, [snap(t) for t in range(5)]), ["ok"] * 5)

    def test_L2_waits_for_confirmation_then_fails_over(self):
        out = run(self.d, [snap(t, down=TENANTS, primary_ok=False) for t in range(3)])
        self.assertEqual(out, ["watching", "watching", "failover"])

    def test_L2_one_blip_resets_the_count(self):
        s = [snap(0, down=TENANTS, primary_ok=False), snap(1, down=TENANTS, primary_ok=False), snap(2),
             snap(3, down=TENANTS, primary_ok=False), snap(4, down=TENANTS, primary_ok=False)]
        self.assertNotIn("failover", run(self.d, s))

    def test_L2_one_tenant_down_is_not_a_path_fault(self):
        out = run(self.d, [snap(t, down=("research",), primary_ok=False) for t in range(6)])
        self.assertEqual(set(out), {"alert"})

    def test_L2_all_down_but_path_answers_is_not_a_path_fault(self):
        out = run(self.d, [snap(t, down=TENANTS, primary_ok=True) for t in range(6)])
        self.assertEqual(set(out), {"alert"})

    def test_L2_application_refusing_is_only_an_alert(self):
        r = self.d.decide(snap(0, service={"building": "REFUSING"}))
        self.assertEqual(r["decision"], "alert")
        self.assertIn("application fault", r["reason"])
        self.assertIsNone(r["target"])

    def test_wrong_tenant_answering_is_an_isolation_alert(self):
        r = self.d.decide(snap(0, service={"research": "WRONG_TENANT"}))
        self.assertEqual(r["decision"], "alert")
        self.assertIn("ISOLATION", r["reason"])

    def test_L3_no_healthy_backup_no_change(self):
        out = run(self.d, [snap(t, down=TENANTS, primary_ok=False, backup_ok=False) for t in range(6)])
        self.assertNotIn("failover", out)
        self.assertEqual(out[-1], "alert")

    def test_L1_only_paths_from_the_design(self):
        r = None
        for t in range(3):
            r = self.d.decide(snap(t, down=TENANTS, primary_ok=False))
        self.assertIn(r["target"], PATHS)

    def test_L4_verified_when_tenants_recover(self):
        run(self.d, [snap(t, down=TENANTS, primary_ok=False) for t in range(3)])
        self.assertEqual(self.d.decide(snap(3, path="backup", primary_ok=False))["decision"], "verified")

    def test_L4_rollback_and_freeze_when_change_does_not_help(self):
        run(self.d, [snap(t, down=TENANTS, primary_ok=False) for t in range(3)])
        out = run(self.d, [snap(t, path="backup", down=TENANTS, primary_ok=False) for t in range(3, 6)])
        self.assertEqual(out, ["watching", "watching", "rollback"])
        r = self.d.decide(snap(6, path="primary", down=TENANTS, primary_ok=False))
        self.assertEqual(r["decision"], "frozen")
        # L7: frozen stays frozen, even when things look fine
        self.assertEqual(self.d.decide(snap(100))["decision"], "frozen")

    def test_L6_failback_only_after_primary_healthy_long_enough(self):
        run(self.d, [snap(t, down=TENANTS, primary_ok=False) for t in range(3)])
        self.d.decide(snap(3, path="backup", primary_ok=False))  # verified
        out = run(self.d, [snap(30 + t, path="backup", primary_ok=True) for t in range(5)])
        self.assertEqual(out, ["ok", "ok", "ok", "ok", "failback"])

    def test_L6_primary_flapping_never_fails_back(self):
        run(self.d, [snap(t, down=TENANTS, primary_ok=False) for t in range(3)])
        self.d.decide(snap(3, path="backup", primary_ok=False))
        s = [snap(30 + t, path="backup", primary_ok=(t % 3 != 2)) for t in range(15)]
        self.assertNotIn("failback", run(self.d, s))

    def test_L5_cooldown_holds_a_change(self):
        run(self.d, [snap(t, down=TENANTS, primary_ok=False) for t in range(3)])
        self.d.decide(snap(3, path="backup", primary_ok=False))
        out = run(self.d, [snap(4 + t, path="backup") for t in range(6)])  # only 4..9 s after the change
        self.assertIn("held", out)
        self.assertNotIn("failback", out)

    def test_L5_budget_freezes_a_flapping_link(self):
        t = 0
        decisions = []
        for cycle in range(4):  # the primary keeps breaking and coming back
            for _ in range(3):
                decisions.append(self.d.decide(snap(t, down=TENANTS, primary_ok=False))["decision"]); t += 30
            decisions.append(self.d.decide(snap(t, path="backup", primary_ok=False))["decision"]); t += 30
            for _ in range(5):
                decisions.append(self.d.decide(snap(t, path="backup"))["decision"]); t += 30
            decisions.append(self.d.decide(snap(t))["decision"]); t += 30
        self.assertEqual(decisions.count("failover") + decisions.count("failback"), 3)
        self.assertEqual(decisions[-1], "frozen")

    def test_unknown_or_mixed_path_is_left_alone(self):
        s = snap(0, down=TENANTS, primary_ok=False)
        s["underlay"]["path"] = "mixed"
        for _ in range(5):
            r = self.d.decide(s)
        self.assertEqual(r["decision"], "alert")
        self.assertIsNone(r["target"])


class FakeAdapter:
    """Records route changes instead of making them."""

    def __init__(self):
        self.routes = {"sw1": "10.80.0.2", "sw2": "10.80.0.1"}
        self.calls = []

    def route_nexthop(self, node, dst):
        return self.routes[node]

    def set_route(self, node, dst, nh):
        self.calls.append((node, dst, nh))
        self.routes[node] = nh
        return ""


SPEC = {"underlay": {"paths": PATHS, "switches": {"sw1": {"vtep": "10.80.255.1"}, "sw2": {"vtep": "10.80.255.2"}, "sw3": {}}}}


class AutoFixActions(unittest.TestCase):
    def test_failover_changes_only_the_vtep_routes(self):
        ad = FakeAdapter()
        f = AutoFix(SPEC, ad, Limits(kill_switch="/nonexistent"))
        for t in range(3):
            out = f.step(snap(t, down=TENANTS, primary_ok=False))
        self.assertEqual(out["decision"], "failover")
        self.assertEqual(sorted(ad.calls), [("sw1", "10.80.255.2", "10.80.0.6"), ("sw2", "10.80.255.1", "10.80.0.9")])
        self.assertEqual(out["routes_after"], {"sw1": "10.80.0.6", "sw2": "10.80.0.9"})

    def test_L7_dry_run_changes_nothing_and_spends_no_budget(self):
        ad = FakeAdapter()
        f = AutoFix(SPEC, ad, Limits(kill_switch="/nonexistent"), dry_run=True)
        outs = [f.step(snap(t, down=TENANTS, primary_ok=False))["decision"] for t in range(10)]
        self.assertEqual(ad.calls, [])
        self.assertIn("failover", outs)
        self.assertNotIn("rollback", outs)
        self.assertEqual(f.d.changes, [])

    def test_L7_kill_switch(self):
        import tempfile
        with tempfile.NamedTemporaryFile() as k:
            ad = FakeAdapter()
            f = AutoFix(SPEC, ad, Limits(kill_switch=k.name))
            outs = [f.step(snap(t, down=TENANTS, primary_ok=False))["decision"] for t in range(5)]
        self.assertEqual(set(outs), {"held"})
        self.assertEqual(ad.calls, [])


if __name__ == "__main__":
    unittest.main()
