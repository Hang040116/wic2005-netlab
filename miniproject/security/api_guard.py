#!/usr/bin/env python3
"""C6 protection: a guard in front of the controller's REST API.

Clients (the monitor, the auto-fix, a teammate's script) talk to this guard, never to the
controller API directly. The guard:

  1. Token authentication. Every request needs `Authorization: Bearer <token>`. Tokens are
     issued per client with `issue`, shown once, and stored only as SHA-256 hashes, so the
     token file is useless to someone who copies it. Tokens expire.
  2. Scopes (least privilege). A "read" token can only GET/HEAD; changes need a "write"
     token. The monitor gets a read token, so if it leaks, nobody can change the network
     with it.
  3. Rate limiting per token. Each token has its own bucket (`rate` requests a second,
     `burst` at once). Past it the guard answers 429 with Retry-After and does not forward,
     so one runaway or abused client can't starve the others or the controller.
  4. Lock-out of guessing. A source address that sends `max_bad` bad tokens within
     `bad_window_s` is refused (429) for `lockout_s`, even if it later shows a valid token.
  5. Only the API is exposed. The controller's own login (/api/v1/auth/token) and the lab
     controls (/api/v1/lab/...) are not reachable through the guard. The controller's
     password stays inside the guard (GW_UPSTREAM_USER / GW_UPSTREAM_PASS from the
     environment): clients never hold it, so it can't leak from them.
  6. Revocation at once. The token file is re-read whenever it changes, so a revoked token
     stops working on its next request, without restarting the guard.
  7. An audit line for every request: when, which client (by name, never the token), from
     where, what, and what the guard decided.

    python3 security/api_guard.py issue  --tokens state/tokens.json --name monitor --scope read [--rate 5 --burst 10 --ttl 86400]
    python3 security/api_guard.py revoke --tokens state/tokens.json --name monitor
    GW_UPSTREAM_USER=netops GW_UPSTREAM_PASS=... \\
    python3 security/api_guard.py serve  --tokens state/tokens.json --upstream http://127.0.0.1:8000 --port 8443

Standard library only.
"""
import argparse
import hashlib
import hmac
import json
import os
import secrets
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

READ_METHODS = {"GET", "HEAD"}
HIDDEN_PREFIXES = ("/api/v1/auth", "/api/v1/lab")


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


# ------------------------------------------------------------------ token store
def load_tokens(path):
    if not os.path.exists(path):
        return {}
    with open(path) as f:
        return json.load(f)


def save_tokens(path, tokens):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(tokens, f, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def issue(path, name, scope, rate=5.0, burst=10, ttl=86400, now=None):
    """Make a new token for `name`; store its hash; return the token (shown once)."""
    if scope not in ("read", "write"):
        raise ValueError("scope must be read or write")
    now = time.time() if now is None else now
    token = "gw_" + secrets.token_urlsafe(24)
    tokens = load_tokens(path)
    tokens[name] = {"sha256": digest(token), "scope": scope, "rate": float(rate), "burst": int(burst),
                    "expires": round(now + ttl), "issued": round(now)}
    save_tokens(path, tokens)
    return token


def revoke(path, name):
    tokens = load_tokens(path)
    existed = tokens.pop(name, None) is not None
    save_tokens(path, tokens)
    return existed


# ------------------------------------------------------------------ the decision logic
class Guard:
    """Decides what to do with a request. No network code, so it can be tested directly.

    check() returns (status, client name or None, reason). status 0 means "forward it".
    """

    def __init__(self, tokens, max_bad=5, bad_window_s=60.0, lockout_s=60.0, clock=time.time, path=None):
        self.path, self.mtime = path, None    # with a path, the token file is re-read when it changes,
        self._set(tokens)                    # so `issue` and `revoke` take effect at once
        if path and os.path.exists(path):
            self.mtime = os.path.getmtime(path)
        self.max_bad, self.bad_window_s, self.lockout_s = max_bad, bad_window_s, lockout_s
        self.clock = clock
        self.buckets = {}                    # name -> (tokens left, last refill time)
        self.bad = {}                        # source -> [times of bad tokens]
        self.locked = {}                     # source -> locked until
        self.lock = threading.Lock()

    def _set(self, tokens):
        self.tokens = tokens                 # name -> record (see issue())
        self.by_hash = {r["sha256"]: n for n, r in tokens.items()}

    def _reload(self):
        if self.path:
            m = os.path.getmtime(self.path) if os.path.exists(self.path) else None
            if m != self.mtime:
                self.mtime = m
                self._set(load_tokens(self.path))

    def _who(self, token):
        h = digest(token)
        for known, name in self.by_hash.items():
            if hmac.compare_digest(known, h):  # constant-time compare
                return name
        return None

    def check(self, source, method, path, auth_header):
        with self.lock:
            self._reload()
            now = self.clock()
            if self.locked.get(source, 0) > now:
                return 429, None, f"source locked out for {self.locked[source] - now:.0f}s after repeated bad tokens"
            if any(path == p or path.startswith(p + "/") for p in HIDDEN_PREFIXES):
                return 403, None, "not exposed through the guard"
            token = auth_header[7:].strip() if auth_header.startswith("Bearer ") else ""
            name = self._who(token) if token else None
            if name is None:
                if token:  # a wrong token is a guess; no token at all is just a mistake
                    hits = [t for t in self.bad.get(source, []) if now - t < self.bad_window_s] + [now]
                    self.bad[source] = hits
                    if len(hits) >= self.max_bad:
                        self.locked[source] = now + self.lockout_s
                        self.bad[source] = []
                        return 429, None, f"{len(hits)} bad tokens in {self.bad_window_s:.0f}s: source locked out for {self.lockout_s:.0f}s"
                    return 401, None, "unknown token"
                return 401, None, "token required"
            rec = self.tokens[name]
            if now > rec["expires"]:
                return 401, name, "token expired"
            if method not in READ_METHODS and rec["scope"] != "write":
                return 403, name, f"{name} has a {rec['scope']} token: {method} needs write"
            left, last = self.buckets.get(name, (float(rec["burst"]), now))
            left = min(float(rec["burst"]), left + (now - last) * rec["rate"])
            if left < 1:
                self.buckets[name] = (left, now)
                return 429, name, f"rate limit: {rec['rate']:g}/s, burst {rec['burst']}"
            self.buckets[name] = (left - 1, now)
            return 0, name, "forward"


# ------------------------------------------------------------------ the HTTP side
class Upstream:
    """The controller API, logged in with the guard's own account."""

    def __init__(self, base, user, password):
        self.base, self.user, self.password = base.rstrip("/"), user, password
        self.token = None
        self.lock = threading.Lock()

    def _login(self):
        req = urllib.request.Request(self.base + "/api/v1/auth/token", method="POST",
                                     data=json.dumps({"username": self.user, "password": self.password}).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=3) as r:
            self.token = json.loads(r.read())["token"]

    def forward(self, method, path, body, headers):
        for attempt in (1, 2):
            with self.lock:
                if self.token is None:
                    self._login()
                tok = self.token
            h = {k: v for k, v in headers.items() if k.lower() in ("content-type", "idempotency-key", "if-match")}
            h["Authorization"] = f"Bearer {tok}"
            req = urllib.request.Request(self.base + path, method=method, data=body or None, headers=h)
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, dict(r.headers), r.read()
            except urllib.error.HTTPError as e:
                if e.code == 401 and attempt == 1:  # the guard's own upstream token expired
                    with self.lock:
                        self.token = None
                    continue
                return e.code, dict(e.headers), e.read()
            except Exception as e:
                return 502, {}, json.dumps({"error": f"controller API unreachable: {type(e).__name__}"}).encode()


def make_handler(guard, upstream, audit_path):
    audit_lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def handle_any(self):
            source = self.client_address[0]
            path = self.path.split("?", 1)[0].rstrip("/") or "/"
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(n) if n else b""
            status, client, reason = guard.check(source, self.command, path, self.headers.get("Authorization", ""))
            if status:
                payload = json.dumps({"error": reason}).encode()
                extra = {"Retry-After": "1"} if status == 429 else {}
                if status == 401:
                    extra["WWW-Authenticate"] = 'Bearer realm="api-guard"'
                self.reply(status, payload, extra)
                result = status
            else:
                code, headers, payload = upstream.forward(self.command, self.path, body, dict(self.headers))
                keep = {k: v for k, v in headers.items() if k.lower() in ("content-type", "x-total-count", "retry-after",
                                                                           "idempotent-replayed", "location", "etag")}
                self.reply(code, payload, keep)
                result, reason = code, "forwarded"
            with audit_lock, open(audit_path, "a") as f:
                f.write(json.dumps({"time": time.strftime("%H:%M:%S"), "client": client, "source": source,
                                    "method": self.command, "path": path, "status": result, "reason": reason}) + "\n")

        def reply(self, code, payload, headers):
            self.send_response(code)
            self.send_header("Content-Length", str(len(payload)))
            if not any(k.lower() == "content-type" for k in headers):
                self.send_header("Content-Type", "application/json")
            for k, v in headers.items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(payload)

        do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = handle_any

        def log_message(self, *args):
            pass

    return Handler


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("issue")
    i.add_argument("--tokens", required=True)
    i.add_argument("--name", required=True)
    i.add_argument("--scope", choices=["read", "write"], required=True)
    i.add_argument("--rate", type=float, default=5.0)
    i.add_argument("--burst", type=int, default=10)
    i.add_argument("--ttl", type=int, default=86400)
    r = sub.add_parser("revoke")
    r.add_argument("--tokens", required=True)
    r.add_argument("--name", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--tokens", required=True)
    s.add_argument("--upstream", required=True)
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8443)
    s.add_argument("--audit", default="state/api-guard-audit.jsonl")
    s.add_argument("--max-bad", type=int, default=5)
    s.add_argument("--lockout", type=float, default=60.0)
    a = ap.parse_args()

    if a.cmd == "issue":
        tok = issue(a.tokens, a.name, a.scope, a.rate, a.burst, a.ttl)
        print(tok)  # shown once; only its hash is stored
        return
    if a.cmd == "revoke":
        print("revoked" if revoke(a.tokens, a.name) else "no such client")
        return
    user, password = os.environ.get("GW_UPSTREAM_USER"), os.environ.get("GW_UPSTREAM_PASS")
    if not (user and password):
        sys.exit("set GW_UPSTREAM_USER and GW_UPSTREAM_PASS (the controller account the guard uses)")
    os.makedirs(os.path.dirname(os.path.abspath(a.audit)), exist_ok=True)
    guard = Guard(load_tokens(a.tokens), max_bad=a.max_bad, lockout_s=a.lockout, path=a.tokens)
    srv = ThreadingHTTPServer((a.host, a.port), make_handler(guard, Upstream(a.upstream, user, password), a.audit))
    print(f"api-guard on {a.host}:{a.port} -> {a.upstream}; {len(guard.tokens)} client token(s)", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
