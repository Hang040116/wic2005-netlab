#!/bin/sh
# Re-create every file in evidence/ from the current week8 folder. Run it in the yanglab container,
# from week8/, with Week 7's API reachable (LAB_API_URL, default http://api:8000) and
#   export LAB_USERNAME=netops LAB_PASSWORD=netops-pass
# Start the API fresh first (docker rm -f api, then docker run ... labapi.py --id 3186).
cd "$(dirname "$0")"
M=${M:-/usr/local/share/yang/modules}
run() { echo "\$ $*"; "$@"; echo "[exit $?]"; echo; }

{
  echo "# $(date '+%Y-%m-%d %H:%M %Z') — pyang $(pyang --version | cut -d' ' -f2), $(yanglint --version)"
  run pyang --strict wic2005-intent.yang
  run pyang -f tree wic2005-intent.yang
  run python3 validate.py intent.yaml
  echo "\$ sh run_tests.sh"; sh run_tests.sh; echo "[exit $?]"
} > evidence/tests.txt 2>&1

{
  echo "# sync.py on an invalid intent: it must stop at the model, before any request."
  echo "# 1) with credentials set"
  run python3 sync.py tests/bad-vlan-4095.yaml --dry-run
  echo "# 2) with no credentials at all: still stops at the model, not at a login error"
  run env -u LAB_USERNAME -u LAB_PASSWORD python3 sync.py tests/bad-vlan-4095.yaml --dry-run
  echo "# 3) the same with another rule broken, and no credentials"
  run env -u LAB_USERNAME -u LAB_PASSWORD python3 sync.py tests/bad-no-deny.yaml --dry-run
} > evidence/gate.txt 2>&1

{
  echo "# 1) Revision 2 (optional 'log' leaf on ACL entries) against revision 1 in old/"
  run pyang --strict wic2005-intent.yang
  echo "\$ pyang -P \$M/ietf --check-update-from old/wic2005-intent.yang wic2005-intent.yang && echo COMPATIBLE"
  pyang -P "$M/ietf" --check-update-from old/wic2005-intent.yang wic2005-intent.yang && echo COMPATIBLE
  echo "[exit $?]"; echo
  echo "# 2) Breaking change in scratch/ (enum icmp removed from protocol) against the same old/"
  echo "\$ diff old/wic2005-intent.yang scratch/wic2005-intent.yang"; diff old/wic2005-intent.yang scratch/wic2005-intent.yang; echo
  echo "\$ pyang -P \$M/ietf --check-update-from old/wic2005-intent.yang scratch/wic2005-intent.yang && echo COMPATIBLE"
  pyang -P "$M/ietf" --check-update-from old/wic2005-intent.yang scratch/wic2005-intent.yang && echo COMPATIBLE
  echo "[exit $?]"
} > evidence/update.txt 2>&1

# Extra evidence (not required): the gate lets a valid intent through, and sync.py still works.
{
  run python3 sync.py intent.yaml --dry-run
  run python3 sync.py intent.yaml
  echo "# second run: empty plan, no writes"
  run python3 sync.py intent.yaml
} > evidence/sync-valid.txt 2>&1

# Extra evidence (lab Steps 5 to 7): example-wifi.yang, its data, and its revision.
{
  run pyang --strict old/example-wifi.yang
  run yanglint -t config old/example-wifi.yang wifi-good.json
  run yanglint -t config old/example-wifi.yang wifi-bad-1.json
  run yanglint -t config old/example-wifi.yang wifi-bad-2.json
  run yanglint -t config old/example-wifi.yang wifi-clients.json
  run yanglint old/example-wifi.yang wifi-clients.json
  echo "\$ pyang -P . --check-update-from old/example-wifi.yang example-wifi.yang && echo COMPATIBLE"
  pyang -P . --check-update-from old/example-wifi.yang example-wifi.yang && echo COMPATIBLE
  echo "[exit $?]"
} > evidence/lab-wifi.txt 2>&1

# Extra evidence for README question 1: a prefix with host bits set, 10.86.40.5/24.
python3 - > evidence/host-bits.txt 2>&1 <<'PY'
import os, subprocess, yaml, requests
src = open("tests/good.yaml").read().replace("src: 10.86.40.0/24, dst: 10.86.99.0/24", "src: 10.86.40.5/24, dst: 10.86.99.0/24")
open("/tmp/host-bits.yaml", "w").write(src)
print("# 1) the model: good.yaml with the first entry's src changed to 10.86.40.5/24")
print("$ python3 validate.py /tmp/host-bits.yaml")
p = subprocess.run(["python3", "validate.py", "/tmp/host-bits.yaml"], capture_output=True, text=True)
print(p.stdout + p.stderr + f"[exit {p.returncode}]\n")
api = os.environ.get("LAB_API_URL", "http://api:8000")
tok = requests.post(f"{api}/api/v1/auth/token", json={"username": os.environ["LAB_USERNAME"],
                    "password": os.environ["LAB_PASSWORD"]}, timeout=5).json()["token"]
body = {"action": "deny", "src": "10.86.40.5/24", "dst": "10.86.99.0/24", "protocol": "any", "description": "host-bits-test"}
print("# 2) the lab API: POST /api/v1/acl/entries with the same entry")
print("$ POST", body)
r = requests.post(f"{api}/api/v1/acl/entries", json=body, headers={"Authorization": f"Bearer {tok}"}, timeout=5)
print(r.status_code, r.text.strip())
PY
echo "evidence/ written:"; ls evidence/
