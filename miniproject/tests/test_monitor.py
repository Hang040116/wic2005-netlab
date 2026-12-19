"""Pure helpers of monitor.py and netadapter.py, and the stand-in's routes from design2.yaml."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import yaml  # noqa: E402
from monitor import tenant_pairs, vni_from_mac  # noqa: E402
from netadapter import parse_ping  # noqa: E402

with open(os.path.join(HERE, "design2.yaml")) as _f:
    SPEC = yaml.safe_load(_f)


class Helpers(unittest.TestCase):
    def test_vni_from_mac(self):
        self.assertEqual(vni_from_mac("02:00:1f:4a:00:32"), 8010)
        self.assertEqual(vni_from_mac("02:00:1f:54:00:32"), 8020)
        self.assertIsNone(vni_from_mac(None))

    def test_parse_ping(self):
        ok = "3 packets transmitted, 3 received, 0% packet loss, time 402ms\nrtt min/avg/max/mdev = 0.031/0.044/0.061/0.012 ms"
        self.assertEqual(parse_ping(ok, 3), {"sent": 3, "received": 3, "loss": 0.0, "rtt_ms": 0.044})
        bad = "3 packets transmitted, 0 received, 100% packet loss, time 2050ms"
        self.assertEqual(parse_ping(bad, 3)["loss"], 1.0)
        self.assertIsNone(parse_ping(bad, 3)["rtt_ms"])
        self.assertEqual(parse_ping("garbage", 3)["loss"], 1.0)

    def test_every_tenant_probe_crosses_the_overlay(self):
        for t in SPEC["tenants"]:
            src, dsts = tenant_pairs(t)
            self.assertTrue(dsts, t["name"])
            for h, _ in dsts:
                self.assertNotEqual(t["hosts"][h][0], t["hosts"][src][0])

    def test_shared_addresses_are_in_different_vnis(self):
        by_net = {}
        for t in SPEC["tenants"]:
            by_net.setdefault(t["network"], set()).add(t["vni"])
        self.assertEqual(len(by_net["10.80.10.0/24"]), 2)


if __name__ == "__main__":
    unittest.main()
