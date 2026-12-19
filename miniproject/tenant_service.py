#!/usr/bin/env python3
"""A tenant's service: a tiny HTTP server that says whose it is.

Startup and Research both answer on 10.80.10.50:8080, so "is 10.80.10.50 up?" means nothing
by itself. Every reply names the tenant, VNI and host that served it, which lets the monitor
prove WHICH tenant's service answered.

    python3 tenant_service.py --tenant startup --vni 8010 --host su50 [--port 8080]

To make the service refuse requests on purpose (an application fault, not a network one),
create /tmp/refuse-<tenant>: it then answers 503 until the file is removed.
"""
import argparse
import json
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tenant", required=True)
    ap.add_argument("--vni", type=int, required=True)
    ap.add_argument("--host", required=True)
    ap.add_argument("--port", type=int, default=8080)
    a = ap.parse_args()
    started = time.time()
    refuse_flag = f"/tmp/refuse-{a.tenant}"

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            refusing = os.path.exists(refuse_flag)
            code = 503 if refusing else 200
            body = json.dumps({
                "tenant": a.tenant, "vni": a.vni, "host": a.host,
                "status": "refusing" if refusing else "ok",
                "uptime_s": round(time.time() - started, 1),
            }).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    ThreadingHTTPServer(("0.0.0.0", a.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
