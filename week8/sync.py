#!/usr/bin/env python3
"""Make the Week 7 lab API hold exactly what intent.yaml says, after the YANG model has accepted it.

    export LAB_USERNAME=netops LAB_PASSWORD=netops-pass   # in the environment, never in this file
    python3 sync.py intent.yaml --dry-run    # validate, read the API, print the plan, change nothing
    python3 sync.py intent.yaml              # validate, plan, apply, then read back and verify

Week 8: the first thing sync.py does is validate.validate() — yanglint against wic2005-intent.yang.
An invalid intent stops here, before any login, plan or request. load_intent() no longer checks any
rule in Python: the model is the only place the rules live.

Reads LAB_API_URL (default http://api:8000), LAB_USERNAME and LAB_PASSWORD from the environment.
"""
import argparse
import os
import random
import sys
import time
import uuid

import yaml

from validate import validate

API = os.environ.get("LAB_API_URL", "http://api:8000")
PROTECTED_VLANS = {1}  # VLAN 1 belongs to the API
ACL_FIELDS = ("action", "src", "dst", "protocol", "port", "description")


# ---------------------------------------------------------------- the intent

def load_intent(path):
    """Read an intent that validate() has already accepted, in the shape the API uses.

    No checks here (Week 8): ids, names, addresses, ports and counts are all enforced by the model.
    Only the API's own representation is filled in — protocol defaults to "any", port to null —
    and any field the API doesn't have (such as revision 2's optional `log`) is not sent.
    """
    with open(path) as f:
        intent = yaml.safe_load(f)
    vlans = {v["id"]: v["name"] for v in intent["vlans"]}
    acl = [{"action": e["action"], "src": e["src"], "dst": e["dst"], "protocol": e.get("protocol", "any"),
            "port": e.get("port"), "description": e["description"]} for e in intent["acl"]]
    return vlans, acl


# ---------------------------------------------------------------- the API

class Client:
    """A logged-in session with the lab API that retries only what is safe to retry."""

    def __init__(self):
        import requests  # imported here, so an invalid intent never even loads the HTTP library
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

    ok, why = validate(a.intent)  # the gate: nothing below runs for an invalid intent
    if not ok:
        print(f"INVALID: {a.intent} breaks wic2005-intent.yang — nothing planned, no request sent.")
        print(why)
        return 1
    print(f"VALID: {a.intent} matches wic2005-intent.yang")

    want_vlans, want_acl = load_intent(a.intent)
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
