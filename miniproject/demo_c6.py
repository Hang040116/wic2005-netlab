#!/usr/bin/env python3
"""C6 demonstration: the controller API without and with the guard (security/api_guard.py).

    python3 demo_c6.py [--out evidence/c6]

No Mininet needed: it starts Week 7's labapi.py as the controller API, then plays the
threats from SECURITY.md against it, first directly and then through the guard:

  A  without the guard
     A1 a leaked controller password is enough to change the network (POST a VLAN)
     A2 password guessing is never slowed down: 20 wrong passwords, 20 plain 401s
     A3 one client flooding the API eats the shared budget: other work gets 429s
  B  with the guard
     B1 no token: 401, nothing reaches the controller
     B2 the monitor's read token can read but not change anything (403): a leaked monitor
        token can't hurt the network
     B3 a client flooding with a valid token is cut off at its own rate (429); the auto-fix's
        write token, with its own bucket, still gets its change through
     B4 the controller's login and lab controls are not reachable through the guard (403)
     B5 an expired token and a revoked token are refused (401); revoking needs no restart
     B6 guessing tokens: after 5 bad ones the source is locked out (429), even with a good token
     B7 the token file holds only hashes; the controller's audit shows only the one write
        the guard let through

Prints everything and writes it to --out/demo.txt and the guard's audit to --out/guard-audit.jsonl.
"""
import argparse
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from security import api_guard  # noqa: E402

LABAPI = os.path.join(HERE, "..", "week7", "labapi.py")
GUARD = os.path.join(HERE, "security", "api_guard.py")


def call(base, method, path, token=None, body=None):
    req = urllib.request.Request(base + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def wait_port(port, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
            return
        except OSError:
            time.sleep(0.1)
    raise SystemExit(f"nothing listening on {port}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(HERE, "evidence", "c6"))
    ap.add_argument("--api-port", type=int, default=8100)
    ap.add_argument("--guard-port", type=int, default=8543)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    state = os.path.join(HERE, "state")
    os.makedirs(state, exist_ok=True)
    tokens = os.path.join(state, "demo-c6-tokens.json")
    audit = os.path.join(a.out, "guard-audit.jsonl")
    for p in (tokens, audit):
        if os.path.exists(p):
            os.remove(p)
    log = open(os.path.join(a.out, "demo.txt"), "w")

    def say(msg=""):
        print(msg, flush=True)
        log.write(msg + "\n")

    def codes(results):
        return " ".join(str(c) for c in results)

    API = f"http://127.0.0.1:{a.api_port}"
    GW = f"http://127.0.0.1:{a.guard_port}"
    procs = [subprocess.Popen([sys.executable, LABAPI, "--id", "3186", "--port", str(a.api_port)],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)]
    try:
        wait_port(a.api_port)
        say("=" * 70)
        say("A. The controller API on its own (labapi.py, default settings)")
        say("=" * 70)

        say("\nA1  A leaked controller password (netops) is all it takes to change the network:")
        c, b = call(API, "POST", "/api/v1/auth/token", body={"username": "netops", "password": "netops-pass"})
        stolen = json.loads(b)["token"]
        c, b = call(API, "POST", "/api/v1/vlans", stolen, {"id": 666, "name": "attacker-vlan"})
        say(f"    login with the leaked password -> token; POST /api/v1/vlans {{id 666}} -> {c}")
        call(API, "DELETE", "/api/v1/vlans/666", stolen)

        say("\nA2  Password guessing is never slowed down (20 wrong passwords for netops):")
        res = [call(API, "POST", "/api/v1/auth/token", body={"username": "netops", "password": f"guess{k}"})[0]
               for k in range(20)]
        say(f"    {codes(res)}")
        c, _ = call(API, "POST", "/api/v1/auth/token", body={"username": "netops", "password": "netops-pass"})
        say(f"    ... and the 21st try, with the right password: {c}. Nothing noticed the 20 failures.")

        say("\nA3  Everyone shares one account, so one client flooding with it starves the rest:")
        res = [call(API, "GET", "/api/v1/vlans", stolen)[0] for _ in range(12)]
        say(f"    flood of 12 GETs with the shared token: {codes(res)}")
        c, _ = call(API, "POST", "/api/v1/vlans", stolen, {"id": 77, "name": "autofix-change"})
        say(f"    the auto-fix, using the same shared account, now tries its change: {c}")
        if c in (200, 201):
            call(API, "DELETE", "/api/v1/vlans/77", stolen)
        time.sleep(1.5)

        # ---------------------------------------------------------------- with the guard
        # A fresh controller API for part B. The guard now does the rate limiting per client, so
        # labapi's own limit (which would count every client as one) is raised out of the way.
        procs[0].terminate()
        procs[0].wait()
        procs[0] = subprocess.Popen([sys.executable, LABAPI, "--id", "3186", "--port", str(a.api_port), "--rate", "100"],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        wait_port(a.api_port)
        mon = api_guard.issue(tokens, "monitor", "read", rate=5, burst=5, ttl=3600)
        fix = api_guard.issue(tokens, "autofix", "write", rate=1, burst=2, ttl=3600)
        teammate = api_guard.issue(tokens, "teammate-script", "read", rate=5, burst=5, ttl=3600)
        old = api_guard.issue(tokens, "old-laptop", "read", rate=5, burst=5, ttl=3600, now=time.time() - 7200)
        procs.append(subprocess.Popen(
            [sys.executable, GUARD, "serve", "--tokens", tokens, "--upstream", API, "--port", str(a.guard_port),
             "--audit", audit, "--max-bad", "5", "--lockout", "60"],
            env={**os.environ, "GW_UPSTREAM_USER": "netops", "GW_UPSTREAM_PASS": "netops-pass"},
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        wait_port(a.guard_port)

        say("\n" + "=" * 70)
        say("B. The same API behind the guard (security/api_guard.py)")
        say("=" * 70)
        say("    tokens issued: monitor (read, 5/s burst 5), autofix (write, 1/s burst 2),")
        say("    teammate-script (read), old-laptop (read, expired an hour ago)")

        say("\nB1  No token:")
        say(f"    GET /api/v1/vlans, no token -> {call(GW, 'GET', '/api/v1/vlans')[0]}")
        say(f"    POST /api/v1/vlans, no token -> {call(GW, 'POST', '/api/v1/vlans', None, {'id': 666, 'name': 'x'})[0]}")

        say("\nB2  The monitor's token can read, but cannot change anything:")
        c, b = call(GW, "GET", "/api/v1/vlans", mon)
        say(f"    GET /api/v1/vlans (monitor) -> {c}: {len(json.loads(b)['items'])} VLANs")
        c, b = call(GW, "POST", "/api/v1/vlans", mon, {"id": 666, "name": "attacker-vlan"})
        say(f"    POST /api/v1/vlans (monitor) -> {c}: {json.loads(b)['error']}")

        say("\nB3  The teammate's script runs away and floods; the auto-fix still gets through:")
        res = [call(GW, "GET", "/api/v1/vlans", teammate)[0] for _ in range(12)]
        say(f"    12 GETs at once with teammate-script's token: {codes(res)}")
        c, b = call(GW, "PUT", "/api/v1/vlans/77", fix, {"name": "autofix-change"})
        say(f"    meanwhile the auto-fix's write token: PUT /api/v1/vlans/77 -> {c}")
        c, b = call(GW, "GET", "/api/v1/vlans", mon)
        say(f"    and the monitor's token: GET /api/v1/vlans -> {c}")

        say("\nB4  The controller's own login and the lab controls are not exposed:")
        say(f"    POST /api/v1/auth/token (netops password) -> "
            f"{call(GW, 'POST', '/api/v1/auth/token', None, {'username': 'netops', 'password': 'netops-pass'})[0]}")
        say(f"    PATCH /api/v1/lab/chaos (with the write token) -> "
            f"{call(GW, 'PATCH', '/api/v1/lab/chaos', fix, {'errors_503': 0.9})[0]}")

        say("\nB5  Expired and revoked tokens:")
        say(f"    old-laptop (expired) GET -> {call(GW, 'GET', '/api/v1/vlans', old)[0]}")
        time.sleep(1.1)  # let teammate-script's bucket refill, so a refusal now can only be the revocation
        say(f"    teammate-script before revoking: GET -> {call(GW, 'GET', '/api/v1/vlans', teammate)[0]}")
        api_guard.revoke(tokens, "teammate-script")
        say(f"    teammate-script right after `api_guard.py revoke` (no restart): GET -> "
            f"{call(GW, 'GET', '/api/v1/vlans', teammate)[0]}")

        say("\nB6  Guessing tokens from one address: locked out at the 5th bad token in 60 s")
        say("    (the revoked token tried in B5 already counts as one)")
        res = [call(GW, "GET", "/api/v1/vlans", f"gw_guess{k}")[0] for k in range(7)]
        say(f"    7 made-up tokens: {codes(res)}")
        c, b = call(GW, "GET", "/api/v1/vlans", mon)
        say(f"    then a REAL token from the same address -> {c}: {json.loads(b)['error']}")
        say("\nB7  What is left to steal, and what reached the controller:")
        with open(tokens) as f:
            stored = json.load(f)
        plain = [t for t in (mon, fix, old) if t in json.dumps(stored)]
        say(f"    token file: {len(stored)} entries, fields {sorted(next(iter(stored.values())))}; "
            f"plaintext tokens found in it: {len(plain)}")
        c, b = call(API, "GET", "/api/v1/lab/audit")
        aud = json.loads(b)
        say(f"    controller audit: {aud['writes']} write(s): " +
            "; ".join(f"{x['method']} {x['path']} -> {x['status']}" for x in aud["items"]))
        with open(audit) as f:
            lines = [json.loads(l) for l in f]
        by = {}
        for l in lines:
            k = "forwarded" if l["reason"] == "forwarded" else str(l["status"])
            by[k] = by.get(k, 0) + 1
        say(f"    guard audit: {len(lines)} requests: {by}")
    finally:
        for p in procs:
            p.terminate()
        log.close()


if __name__ == "__main__":
    main()
