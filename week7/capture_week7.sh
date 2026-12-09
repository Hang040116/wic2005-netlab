#!/bin/sh
# Re-create lab7/ and evidence/ for Week 7, in the course's two-container setup:
#   api     python:3.12 running labapi.py --id 3186 on the apilab network
#   client  python:3.12 with requests and pyyaml (pip install requests pyyaml), same network
# Run from week7/ on the laptop:  sh capture_week7.sh
# CLIENT_IMAGE can name an image that already has requests and pyyaml installed.
set -eu
cd "$(dirname "$0")"
ID=3186
CLIENT_IMAGE=${CLIENT_IMAGE:-python:3.12}
CREDS="-e LAB_USERNAME=netops -e LAB_PASSWORD=netops-pass"   # lab-only accounts, from the course handout

api() {  # start a fresh API with extra labapi.py flags
  docker rm -f api >/dev/null 2>&1 || true
  docker run -d --name api --network apilab -v "$PWD:/lab" -w /lab python:3.12 python3 labapi.py --id $ID "$@" >/dev/null
  until docker exec client curl -s -o /dev/null http://api:8000/api/v1/; do sleep 0.5; done
}
client() { docker exec -i $CREDS client bash -s; }
audit() { docker exec client sh -c 'echo "\$ curl -s http://api:8000/api/v1/lab/audit"; curl -s http://api:8000/api/v1/lab/audit'; }

docker network create apilab >/dev/null 2>&1 || true
docker rm -f client >/dev/null 2>&1 || true
docker run -d --name client --network apilab -v "$PWD:/lab" -w /lab "$CLIENT_IMAGE" sleep infinity >/dev/null
docker exec client python3 -c 'import requests, yaml' 2>/dev/null || docker exec client pip install -q requests pyyaml
mkdir -p lab7 evidence

# ------------------------------------------------------------------ lab, Steps 0 to 7
api
docker logs api > lab7/api-start.txt 2>&1
docker network inspect apilab > lab7/network-inspect.txt

client > lab7/status.txt 2>&1 <<'EOF'
A=http://api:8000/api/v1
J='Content-Type: application/json'
TOKEN=$(curl -s -X POST $A/auth/token -H "$J" -d '{"username": "netops", "password": "netops-pass"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["token"])')
VIEWER=$(curl -s -X POST $A/auth/token -H "$J" -d '{"username": "viewer", "password": "viewer-pass"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["token"])')
H="Authorization: Bearer $TOKEN"
show() { sleep 0.5; echo "\$ $1"; eval "$2" | tr -d '\r'; echo; }
show "curl -i $A/vlans   (no token)" "curl -s -i $A/vlans"
show "curl -i $A/vlans -H 'Authorization: Bearer \$TOKEN'" "curl -s -i $A/vlans -H \"$H\""
show "404: curl -i $A/vlans/77" "curl -s -i $A/vlans/77 -H \"$H\""
show "405: curl -i -X POST $A/vlans/10" "curl -s -i -X POST $A/vlans/10 -H \"$H\" -H \"$J\" -d '{\"name\": \"users\"}'"
show "400: curl -i -X POST $A/vlans -d '{\"id\": 30, \"name\": guest}'" "curl -s -i -X POST $A/vlans -H \"$H\" -H \"$J\" -d '{\"id\": 30, \"name\": guest}'"
show "422: curl -i -X PUT $A/vlans/5000 -d '{\"name\": \"too-big\"}'" "curl -s -i -X PUT $A/vlans/5000 -H \"$H\" -H \"$J\" -d '{\"name\": \"too-big\"}'"
show "409: curl -i -X POST $A/vlans -d '{\"id\": 10, \"name\": \"users\"}'" "curl -s -i -X POST $A/vlans -H \"$H\" -H \"$J\" -d '{\"id\": 10, \"name\": \"users\"}'"
show "403: curl -i -X PUT $A/vlans/30 -d '{\"name\": \"guests\"}'   (viewer token)" "curl -s -i -X PUT $A/vlans/30 -H \"Authorization: Bearer $VIEWER\" -H \"$J\" -d '{\"name\": \"guests\"}'"
sleep 2
echo "\$ for i in \$(seq 10); do curl -s -o /dev/null -w '%{http_code} ' $A/vlans -H 'Authorization: Bearer \$TOKEN'; done"
for i in $(seq 10); do curl -s -o /dev/null -w '%{http_code} ' $A/vlans -H "$H"; done; echo
EOF

client > lab7/audit-step3.txt 2>&1 <<'EOF'
A=http://api:8000/api/v1
J='Content-Type: application/json'
sleep 1
TOKEN=$(curl -s -X POST $A/auth/token -H "$J" -d '{"username": "netops", "password": "netops-pass"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["token"])')
H="Authorization: Bearer $TOKEN"
ACE='{"action": "deny", "src": "10.86.30.0/24", "dst": "10.86.20.0/24", "protocol": "tcp", "port": 22, "description": "guests-no-ssh"}'
curl -s -X DELETE http://api:8000/api/v1/lab/audit
code() { sleep 0.5; curl -s -o /dev/null -w '%{http_code}' "$@"; }
echo "PUT /vlans/30 {name: guests}, twice:    $(code -X PUT $A/vlans/30 -H "$H" -H "$J" -d '{"name": "guests"}') $(code -X PUT $A/vlans/30 -H "$H" -H "$J" -d '{"name": "guests"}')"
echo "DELETE /vlans/99, twice:                 $(code -X DELETE $A/vlans/99 -H "$H") $(code -X DELETE $A/vlans/99 -H "$H")"
echo "POST /acl/entries guests-no-ssh, twice:  $(code -X POST $A/acl/entries -H "$H" -H "$J" -d "$ACE") $(code -X POST $A/acl/entries -H "$H" -H "$J" -d "$ACE")"
echo "Same POST twice with Idempotency-Key: guests-no-ssh-1:"
for i in 1 2; do sleep 0.5; curl -s -i -X POST $A/acl/entries -H "$H" -H "$J" -H 'Idempotency-Key: guests-no-ssh-1' -d "$ACE" | tr -d '\r' | grep -E '^HTTP|^Idempotent-Replayed|^Location'; done
echo
echo '$ curl -s http://api:8000/api/v1/lab/audit'
curl -s http://api:8000/api/v1/lab/audit
EOF

client > lab7/retry.txt 2>&1 <<'EOF'
A=http://api:8000/api/v1
export LAB_API_TOKEN=$(curl -s -X POST $A/auth/token -H 'Content-Type: application/json' -d '{"username": "netops", "password": "netops-pass"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["token"])')
curl -s -X PUT http://api:8000/api/v1/lab/chaos -H 'Content-Type: application/json' -d '{"lose_responses": 0.5}'; echo
for i in 1 2 3 4 5; do
  curl -s -X DELETE http://api:8000/api/v1/lab/audit
  echo "== retry_naive.py, run $i"; python3 retry_naive.py 3186
  echo "audit: $(curl -s http://api:8000/api/v1/lab/audit | python3 -c 'import sys,json;d=json.load(sys.stdin);print(d["writes"], "write(s):", [w["change"] for w in d["items"]])')"
done
EOF

client > lab7/audit-step4.txt 2>&1 <<'EOF'
A=http://api:8000/api/v1
export LAB_API_TOKEN=$(curl -s -X POST $A/auth/token -H 'Content-Type: application/json' -d '{"username": "netops", "password": "netops-pass"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["token"])')
echo "chaos: $(curl -s http://api:8000/api/v1/lab/chaos)"
for i in 1 2 3; do
  curl -s -X DELETE http://api:8000/api/v1/lab/audit
  echo "== retry_safe.py, run $i"; python3 retry_safe.py 3186
  echo '$ curl -s http://api:8000/api/v1/lab/audit'
  curl -s http://api:8000/api/v1/lab/audit
done
curl -s -X PUT http://api:8000/api/v1/lab/chaos -H 'Content-Type: application/json' -d '{}'; echo
EOF

client > lab7/inventory.txt 2>&1 <<'EOF'
curl -s -X PUT http://api:8000/api/v1/lab/chaos -H 'Content-Type: application/json' -d '{"errors_503": 0.2}'; echo
python3 inventory.py
EOF

client > lab7/openapi.txt 2>&1 <<'EOF'
A=http://api:8000/api/v1
curl -s -X PUT http://api:8000/api/v1/lab/chaos -H 'Content-Type: application/json' -d '{}' >/dev/null
curl -s http://api:8000/openapi.json > /tmp/openapi.json
python3 - <<'PY'
import json
d = json.load(open("/tmp/openapi.json"))
dev = d["paths"]["/api/v1/devices"]["get"]
print("devices parameters:")
for p in dev.get("parameters", []):
    print("  ", p["name"], json.dumps(p.get("schema")), "-", p.get("description", ""))
print("methods on /api/v1/acl/entries/{id}:", [m.upper() for m in d["paths"]["/api/v1/acl/entries/{id}"] if m != "parameters"])
for p in d["paths"]["/api/v1/acl/entries"]["post"].get("parameters", []):
    print("Idempotency-Key:" if p["name"] == "Idempotency-Key" else p["name"] + ":", p.get("description", ""))
PY
TOKEN=$(curl -s -X POST $A/auth/token -H 'Content-Type: application/json' -d '{"username": "netops", "password": "netops-pass"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["token"])')
echo '$ curl -s "http://api:8000/api/v1/devices?site=penang&limit=50"   (first 5 of the page shown)'
curl -s -i "$A/devices?site=penang&limit=50" -H "Authorization: Bearer $TOKEN" | tr -d '\r' | grep -i '^X-Total-Count'
curl -s "$A/devices?site=penang&limit=50" -H "Authorization: Bearer $TOKEN" | python3 -c 'import sys,json;[print("  ",d) for d in json.load(sys.stdin)["items"][:5]]'
EOF
rm -f devices.json

api --token-ttl 5 --rate 2
client > lab7/expiry.txt 2>&1 <<'EOF'
python3 inventory.py
EOF
rm -f devices.json

# ------------------------------------------------------------------ assignment, E3
api
{ echo '$ python3 sync.py intent.yaml --dry-run'; client <<'EOF'
python3 sync.py intent.yaml --dry-run; echo "[exit $?]"
echo; echo '$ curl -s http://api:8000/api/v1/lab/audit'; curl -s http://api:8000/api/v1/lab/audit
EOF
} > evidence/dry-run.txt 2>&1

api
client > evidence/apply.txt 2>&1 <<'EOF'
A=http://api:8000/api/v1
echo '$ curl -s -X PUT http://api:8000/api/v1/lab/chaos -d {"lose_responses": 0.3, "errors_503": 0.2}'
curl -s -X PUT http://api:8000/api/v1/lab/chaos -H 'Content-Type: application/json' -d '{"lose_responses": 0.3, "errors_503": 0.2}'; echo
echo '$ python3 sync.py intent.yaml'; python3 sync.py intent.yaml; echo "[exit $?]"
echo; echo '$ curl -s http://api:8000/api/v1/lab/audit'; curl -s http://api:8000/api/v1/lab/audit
TOKEN=$(curl -s -X POST $A/auth/token -H 'Content-Type: application/json' -d '{"username": "netops", "password": "netops-pass"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["token"])')
for p in vlans acl/entries; do
  echo; echo "\$ curl -s $A/$p"
  until curl -sf "$A/$p" -H "Authorization: Bearer $TOKEN" -o /tmp/r.json; do sleep 1; done; cat /tmp/r.json
done
EOF

client > evidence/second-run.txt 2>&1 <<'EOF'
echo "chaos still on: $(curl -s http://api:8000/api/v1/lab/chaos | tr -d '\n ')"
W=$(curl -s http://api:8000/api/v1/lab/audit | python3 -c 'import sys,json;print(json.load(sys.stdin)["writes"])')
echo "audit before: $W write(s)"
echo '$ python3 sync.py intent.yaml'; python3 sync.py intent.yaml; echo "[exit $?]"
echo "audit after: $(curl -s http://api:8000/api/v1/lab/audit | python3 -c 'import sys,json;print(json.load(sys.stdin)["writes"])') write(s)"
EOF

api --token-ttl 3 --rate 2
client > evidence/expiry.txt 2>&1 <<'EOF'
echo '# API started with: python3 labapi.py --id 3186 --token-ttl 3 --rate 2'
echo '$ python3 sync.py intent.yaml'; python3 sync.py intent.yaml; echo "[exit $?]"
echo; echo '$ python3 sync.py intent.yaml   (again: nothing to do)'; python3 sync.py intent.yaml; echo "[exit $?]"
EOF

docker rm -f api client >/dev/null
echo "lab7/ and evidence/ written"
