#!/usr/bin/env python3
"""Make the Week 7 lab API hold exactly what intent.yaml says.

    export LAB_USERNAME=netops LAB_PASSWORD=netops-pass   # in the environment, never in this file
    python3 sync.py intent.yaml --dry-run    # check, read the API, print the plan, change nothing
    python3 sync.py intent.yaml              # check, plan, apply, then read back and verify

load_intent() checks the rules in intent.yaml's comments before anything else, so a broken intent
stops before any login, plan or request.

Reads LAB_API_URL (default http://api:8000), LAB_USERNAME and LAB_PASSWORD from the environment.
"""
import argparse
import ipaddress
import os
import random
import re
import sys
import time
import uuid

import yaml

API = os.environ.get("LAB_API_URL", "http://api:8000")
PROTECTED_VLANS = {1}  # VLAN 1 belongs to the API
ACL_FIELDS = ("action", "src", "dst", "protocol", "port", "description")


# ---------------------------------------------------------------- the intent

NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
BLOCK = ipaddress.ip_network("10.86.0.0/16")


class IntentError(Exception):
    pass


def load_intent(path):
    """Read intent.yaml, check every rule in its comments, and return (vlans, acl) in the API's shape.

    Raises IntentError listing every problem found, so a broken intent never reaches the API.
    """
    try:
        with open(path) as f:
            intent = yaml.safe_load(f) or {}
    except (OSError, yaml.YAMLError) as e:
        raise IntentError(f"can't read {path}: {e}")
    problems = []
    vlans = {}
    for v in intent.get("vlans") or []:
        vid, name = v.get("id"), v.get("name")
        if not isinstance(vid, int) or not 2 <= vid <= 4094:
            problems.append(f"VLAN id {vid!r}: must be 2 to 4094")
        elif vid in vlans:
            problems.append(f"VLAN {vid} is listed twice")
        if not isinstance(name, str) or not NAME_RE.match(name):
            problems.append(f"VLAN {vid}: name {name!r} must be 1 to 32 letters, digits, '-' or '_'")
        vlans[vid] = name
    if len(vlans) < 6:
        problems.append(f"{len(vlans)} VLANs: at least 6 are needed")
    acl = []
    for i, e in enumerate(intent.get("acl") or [], 1):
        entry = {"action": e.get("action"), "src": e.get("src"), "dst": e.get("dst"),
                 "protocol": e.get("protocol", "any"), "port": e.get("port"), "description": e.get("description", "")}
        if entry["action"] not in ("permit", "deny"):
            problems.append(f"ACL entry {i}: action must be permit or deny")
        for k in ("src", "dst"):
            try:
                net = ipaddress.ip_network(entry[k], strict=True)
                if not net.subnet_of(BLOCK):
                    problems.append(f"ACL entry {i}: {k} {entry[k]} is outside {BLOCK}")
            except (TypeError, ValueError):
                problems.append(f"ACL entry {i}: {k} {entry[k]!r} is not a network such as 10.86.20.0/24")
        if entry["protocol"] not in ("any", "tcp", "udp", "icmp"):
            problems.append(f"ACL entry {i}: protocol must be any, tcp, udp or icmp")
        port = entry["port"]
        if port is not None and (entry["protocol"] not in ("tcp", "udp") or not isinstance(port, int)
                                 or not 1 <= port <= 65535):
            problems.append(f"ACL entry {i}: a port is only for tcp or udp, 1 to 65535")
        acl.append(entry)
    if len(acl) < 4:
        problems.append(f"{len(acl)} ACL entries: at least 4 are needed")
    for action in ("permit", "deny"):
        if not any(e["action"] == action for e in acl):
            problems.append(f"the ACL needs at least one {action} entry")
    if not any(e["port"] is not None for e in acl):
        problems.append("the ACL needs at least one entry with a port")
    if problems:
        raise IntentError("\n".join(f"  - {p}" for p in problems))
    return vlans, acl


# ---------------------------------------------------------------- the API

class Client:
    """A logged-in session with the lab API that retries only what is safe to retry."""

    def __init__(self):
        import requests
        self.http = requests
        self.token = None
        self.requests = 0
        self.writes = 0

    def login(self):
        try:
            user, password = os.environ["LAB_USERNAME"], os.environ["LAB_PASSWORD"]
        except KeyError:
            sys.exit("Set LAB_USERNAME and LAB_PASSWORD in the environment first.")
        r = self.send_raw("POST", f"{API}/api/v1/auth/token", json={"username": user, "password": password},
                          auth=False)
        r.raise_for_status()
        self.token = r.json()["token"]
        print(f"logged in as {user}")

    def send_raw(self, method, url, auth=True, **kw):
        headers = kw.pop("headers", {})
        if auth:
            headers["Authorization"] = f"Bearer {self.token}"
        self.requests += 1
        return self.http.request(method, url, headers=headers, timeout=5, **kw)

    def call(self, method, path, safe, **kw):
        """Send one request until it succeeds.

        401 -> log in again and resend; 429 -> wait Retry-After; 503 or no response -> back off and
        resend, but only if the request is safe to repeat (GET, PUT, DELETE, or a POST that carries
        an Idempotency-Key). Other failures stop the run.
        """
        if self.token is None:
            self.login()
        url = f"{API}{path}"
        delay, failures = 1.0, 0
        while True:
            try:
                r = self.send_raw(method, url, **kw)
            except (self.http.ConnectionError, self.http.Timeout):
                if not safe:
                    sys.exit(f"{method} {path}: no response, and it isn't safe to repeat — check the API by hand")
                r = None
            if r is not None and r.status_code == 401:
                print("  token rejected (expired?): logging in again")
                self.login()
                continue
            if r is not None and r.status_code == 429:
                time.sleep(float(r.headers.get("Retry-After", "1")))
                continue
            if r is None or (r.status_code == 503 and safe):
                failures += 1
                if failures > 6:
                    sys.exit(f"{method} {path}: gave up after {failures} failed tries")
                pause = delay + random.uniform(0, 0.3)
                print(f"  {method} {path}: {'no response' if r is None else '503'}, retrying in {pause:.1f}s")
                time.sleep(pause)
                delay *= 2
                continue
            if method == "DELETE" and r.status_code == 404:
                return r  # already gone: a retried DELETE whose first response was lost
            if r.status_code >= 400:
                sys.exit(f"{method} {path}: {r.status_code} {r.text.strip()}")
            return r

    def get(self, path):
        return self.call("GET", path, safe=True).json()

    def write(self, method, path, **kw):
        self.writes += 1
        return self.call(method, path, safe=True, **kw)


def read_state(c):
    vlans = {v["id"]: v["name"] for v in c.get("/api/v1/vlans")["items"]}
    acl = sorted(c.get("/api/v1/acl/entries")["items"], key=lambda e: e["id"])
    return vlans, acl


def same_entry(api_entry, want):
    return all(api_entry.get(k) == want.get(k) for k in ACL_FIELDS)


# ---------------------------------------------------------------- plan, apply, verify

def plan(want_vlans, want_acl, have_vlans, have_acl):
    """The changes, in order. ACLs are ordered: keep the longest matching prefix, redo the rest."""
    steps = []
    for vid, name in sorted(want_vlans.items()):
        if vid not in have_vlans:
            steps.append(("create VLAN", vid, name))
        elif have_vlans[vid] != name:
            steps.append(("rename VLAN", vid, name))
    for vid in sorted(have_vlans):
        if vid not in want_vlans and vid not in PROTECTED_VLANS:
            steps.append(("delete VLAN", vid, have_vlans[vid]))
    keep = 0
    while keep < min(len(have_acl), len(want_acl)) and same_entry(have_acl[keep], want_acl[keep]):
        keep += 1
    for e in have_acl[keep:]:
        steps.append(("delete ACL entry", e["id"], e.get("description", "")))
    for e in want_acl[keep:]:
        steps.append(("add ACL entry", None, e))
    return steps


def show(step):
    what, key, arg = step
    if what == "add ACL entry":
        port = "" if arg["port"] is None else f"/{arg['port']}"
        return f"  + {what}: {arg['action']} {arg['src']} -> {arg['dst']} {arg['protocol']}{port} ({arg['description']})"
    sign = {"create VLAN": "+", "rename VLAN": "~"}.get(what, "-")
    return f"  {sign} {what} {key}: {arg}"


def apply(c, steps):
    for what, key, arg in steps:
        if what in ("create VLAN", "rename VLAN"):
            c.write("PUT", f"/api/v1/vlans/{key}", json={"id": key, "name": arg})  # PUT: idempotent
        elif what == "delete VLAN":
            c.write("DELETE", f"/api/v1/vlans/{key}")
        elif what == "delete ACL entry":
            c.write("DELETE", f"/api/v1/acl/entries/{key}")
        elif what == "add ACL entry":
            body = {k: v for k, v in arg.items() if v is not None}
            c.write("POST", "/api/v1/acl/entries", json=body, headers={"Idempotency-Key": str(uuid.uuid4())})
        print(show((what, key, arg)).replace("  ", "  done ", 1))


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("intent")
    ap.add_argument("--dry-run", action="store_true", help="print the plan and change nothing")
    a = ap.parse_args()

    try:
        want_vlans, want_acl = load_intent(a.intent)
    except IntentError as e:
        print(f"INVALID: {a.intent} — nothing planned, no request sent.")
        print(e)
        return 1
    print(f"intent: {len(want_vlans)} VLANs, {len(want_acl)} ACL entries")
    c = Client()
    have_vlans, have_acl = read_state(c)
    steps = plan(want_vlans, want_acl, have_vlans, have_acl)
    print(f"plan: {len(steps)} change(s)" + (" — nothing to do" if not steps else ""))
    for s in steps:
        print(show(s))
    if a.dry_run:
        print("dry run: nothing changed")
        return 0

    apply(c, steps)
    got_vlans, got_acl = read_state(c)
    vlans_ok = {k: v for k, v in got_vlans.items() if k not in PROTECTED_VLANS} == want_vlans
    acl_ok = len(got_acl) == len(want_acl) and all(same_entry(g, w) for g, w in zip(got_acl, want_acl))
    print(f"{c.writes} write(s), {c.requests} request(s) in all")
    if vlans_ok and acl_ok:
        print("VERIFIED: the API matches the intent")
        return 0
    print(f"MISMATCH: VLANs {'ok' if vlans_ok else 'differ'}, ACL {'ok' if acl_ok else 'differs'}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
