"""The C6 guard's decisions (security/api_guard.py Guard), with a fake clock."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from security import api_guard  # noqa: E402


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "tokens.json")
        self.clock = Clock()
        self.read = api_guard.issue(self.path, "monitor", "read", rate=2, burst=3, ttl=600, now=self.clock.t)
        self.write = api_guard.issue(self.path, "autofix", "write", rate=1, burst=1, ttl=600, now=self.clock.t)
        self.g = api_guard.Guard(api_guard.load_tokens(self.path), max_bad=3, bad_window_s=60, lockout_s=30,
                                 clock=self.clock, path=self.path)

    def check(self, token, method="GET", path="/api/v1/vlans", src="10.0.0.1"):
        return self.g.check(src, method, path, f"Bearer {token}" if token else "")[0]

    def test_no_token(self):
        self.assertEqual(self.check(None), 401)

    def test_unknown_token(self):
        self.assertEqual(self.check("gw_nope"), 401)

    def test_read_token_reads(self):
        self.assertEqual(self.check(self.read), 0)

    def test_read_token_cannot_write(self):
        for m in ("POST", "PUT", "PATCH", "DELETE"):
            self.assertEqual(self.check(self.read, m), 403)

    def test_write_token_writes(self):
        self.assertEqual(self.check(self.write, "PUT"), 0)

    def test_hidden_paths(self):
        self.assertEqual(self.check(self.write, "POST", "/api/v1/auth/token"), 403)
        self.assertEqual(self.check(self.write, "PATCH", "/api/v1/lab/chaos"), 403)

    def test_rate_limit_and_refill(self):
        self.assertEqual([self.check(self.read) for _ in range(5)], [0, 0, 0, 429, 429])
        self.clock.t += 1.0  # 2 per second refill
        self.assertEqual([self.check(self.read) for _ in range(3)], [0, 0, 429])

    def test_buckets_are_per_client(self):
        for _ in range(10):
            self.check(self.read)
        self.assertEqual(self.check(self.write, "PUT"), 0)

    def test_expiry(self):
        self.clock.t += 601
        self.assertEqual(self.check(self.read), 401)

    def test_lockout_after_bad_tokens_even_with_good_token(self):
        self.assertEqual([self.check(f"gw_bad{k}") for k in range(3)], [401, 401, 429])
        self.assertEqual(self.check(self.read), 429)
        self.assertEqual(self.check(self.read, src="10.0.0.2"), 0)  # other sources unaffected
        self.clock.t += 31
        self.assertEqual(self.check(self.read), 0)

    def test_missing_token_is_not_counted_as_guessing(self):
        for _ in range(10):
            self.check(None)
        self.assertEqual(self.check(self.read), 0)

    def test_revoke_takes_effect_without_restart(self):
        self.assertEqual(self.check(self.read), 0)
        api_guard.revoke(self.path, "monitor")
        os.utime(self.path, (self.clock.t + 5, self.clock.t + 5))  # make sure the mtime moves
        self.assertEqual(self.check(self.read), 401)

    def test_file_holds_hashes_only(self):
        with open(self.path) as f:
            text = f.read()
        self.assertNotIn(self.read, text)
        self.assertNotIn(self.write, text)
        self.assertEqual(oct(os.stat(self.path).st_mode & 0o777), "0o600")
        rec = json.loads(text)["monitor"]
        self.assertEqual(rec["sha256"], api_guard.digest(self.read))


if __name__ == "__main__":
    unittest.main()
