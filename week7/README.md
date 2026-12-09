# Week 7: Make the API match your intent

Student ID suffix 3186, so NN = 86: every address is in **10.86.0.0/16**, and the lab API serves 286 devices (200 + 86). The full student ID is not stored here.

`intent.yaml` is the desired state: seven VLANs and seven ACL entries for a small studio network. `sync.py` reads the API, plans the difference, applies it with requests that are safe to retry, and reads the result back. Everything was run in the course's two-container setup: `api` (python:3.12, `labapi.py --id 3186`) and `client` (python:3.12 with requests and pyyaml), both on the `apilab` Docker network.

```
week7/
├── intent.yaml        the whole truth: 7 VLANs, 7 ACL entries
├── sync.py            plan, apply, verify (E2)
├── inventory.py       lab Steps 5 and 6: get_page() and get_all() written
├── retry_naive.py     course file, unchanged
├── retry_safe.py      lab Step 4: the same POST, made safe with an Idempotency-Key
├── labapi.py          course practice API, unchanged
├── capture_week7.sh   re-creates lab7/ and evidence/ with the two containers
├── lab7/              lab evidence: status codes, audits, inventory, expiry, OpenAPI
└── evidence/          dry-run.txt, apply.txt, second-run.txt, expiry.txt
```

## Run it

```sh
docker network create apilab
docker run -d --name api --network apilab -v "${PWD}:/lab" -w /lab python:3.12 python3 labapi.py --id 3186
docker run -it --rm --name client --network apilab -v "${PWD}:/lab" -w /lab python:3.12 bash
pip install requests pyyaml
export LAB_USERNAME=netops LAB_PASSWORD=netops-pass
python3 sync.py intent.yaml --dry-run
python3 sync.py intent.yaml
```

`sh capture_week7.sh`, run on the laptop from this folder, repeats every lab step and every E3 run, and starts a fresh API wherever the assignment asks for one.

## The intent (E1)

| VLAN | Name | LAN |
| --- | --- | --- |
| 10 | studio-staff | 10.86.10.0/24 |
| 20 | render-servers | 10.86.20.0/24 |
| 30 | archive | 10.86.30.0/24 |
| 40 | guest-wifi | 10.86.40.0/24 |
| 50 | voip | 10.86.50.0/24 |
| 60 | printers | 10.86.60.0/24 |
| 99 | mgmt | 10.86.99.0/24 |

The ACL, in order: guests may not reach management or the render servers (2 denies); staff may reach the render servers on tcp/443, the archive on tcp/445 and ping the printers; VoIP phones may reach the SIP server 10.86.20.10/32 on udp/5060; management may SSH anywhere in 10.86.0.0/16. That gives 5 permits, 2 denies and 4 entries with ports.

`load_intent()` checks every rule in the file's comments before anything is sent: VLAN ids 2 to 4094, listed once, at least 6; names of 1 to 32 letters, digits, `-` or `_`; at least 4 ACL entries with a permit, a deny and a port; addresses that are real networks inside 10.86.0.0/16 (`ipaddress.ip_network(strict=True)` and `subnet_of`); ports only on tcp or udp, 1 to 65535. If any rule fails, it lists every problem and exits before logging in.

## Evidence (E3)

| File | Fresh API | What it shows |
| --- | --- | --- |
| `evidence/dry-run.txt` | yes | the 14-change plan; the audit afterwards shows `"writes": 0` |
| `evidence/apply.txt` | yes, chaos `{"lose_responses": 0.3, "errors_503": 0.2}` | lost responses and 503s retried; `VERIFIED`; the audit has exactly 14 writes; the VLANs and ACL entries read back are exactly the intent, with no duplicate entries |
| `evidence/second-run.txt` | no, chaos still on | `plan: 0 change(s)`, `0 write(s)`; the audit count is 14 before and after |
| `evidence/expiry.txt` | yes, `--token-ttl 3 --rate 2` | `token rejected (expired?): logging in again` twice, then `VERIFIED`; a second run plans nothing |

## Lab (Steps 0 to 7)

| File | Step |
| --- | --- |
| `lab7/network-inspect.txt`, `lab7/api-start.txt` | 0: the apilab network, and the API's start line (286 devices on 10.86.0.0/16) |
| `lab7/status.txt` | 1 and 2: 401 without a token, then 404, 405, 400, 422, 409, 403 on purpose, and ten GETs in a row: `200 200 200 200 200 429 429 429 429 429` |
| `lab7/audit-step3.txt` | 3: PUT twice gives 201 then 200, DELETE twice gives 204 then 404, POST twice gives two identical entries; with `Idempotency-Key: guests-no-ssh-1` the second reply is `Idempotent-Replayed: true` and the audit adds only one entry |
| `lab7/retry.txt` | 4: `retry_naive.py` five times with half the responses lost; any run that lost a reply left duplicate entries |
| `lab7/audit-step4.txt` | 4: `retry_safe.py`, same chaos, three runs; each audit shows `"writes": 1` |
| `lab7/inventory.txt` | 5: `inventory.py` with 20% 503s; 286 devices read, matching `X-Total-Count` |
| `lab7/expiry.txt` | 6: 5-second tokens, 2 requests a second; two 401s, two fresh logins, all 286 devices read |
| `lab7/openapi.txt` | 7: what the OpenAPI document says, and the devices at one site |

### Lab questions

**What does `docker network inspect apilab` show, and how is it built from Week 6's building blocks?**
A `bridge`-driver network with subnet 172.18.0.0/16 and gateway 172.18.0.1, and the two containers attached: `client` at 172.18.0.2 and `api` at 172.18.0.3, each with its own MAC address. Under it are Week 6's parts: each container is a network namespace, each is plugged into a Linux bridge (`br-<network id>`) on the host through a veth pair, and the bridge learns their MACs like any switch. The gateway address is the bridge's own interface. Docker adds one thing Week 6 didn't have: a small DNS server, which is why the client can reach `http://api:8000` by name.

**For each status code in Step 2, what should a client do next, and which should it never retry?**
- **401:** log in again, then resend the same request once.
- **404:** stop. The resource isn't there, or the URL is wrong. A DELETE that gets 404 has already got what it wanted.
- **405:** fix the method. The `Allow` header says which methods work.
- **400:** fix the request body. It isn't valid JSON.
- **422:** fix the data. VLAN 5000 is outside 1 to 4094.
- **409:** use PUT instead of POST, because the VLAN already exists.
- **403:** use an account that is allowed to write. The viewer is read-only.
- **429:** wait the `Retry-After` seconds, then resend.

Never retry 400, 403, 404, 405, 409 or 422 unchanged: the same request will fail the same way. Only 429, 503 and lost responses are worth retrying, and a lost response only for a request that is safe to repeat.

**Why did `retry_naive.py` create duplicates, and how exactly does the fix prevent them? Why must the Idempotency-Key be chosen once, before the first attempt?**
With `lose_responses` at 0.5 the server *applies* the POST and then drops the connection. The client sees a `ConnectionError`, can't tell "never arrived" from "done but the reply was lost", and sends the POST again. POST isn't idempotent, so each lost reply becomes an extra entry: `lab7/retry.txt` shows it: every run whose reply was lost left more than one identical entry. `retry_safe.py` makes one key (`uuid4()`) before the loop and sends it with every attempt. The server stores the key with the fingerprint of the body and the result of the first request it applied. When the retry arrives with the same key and body, it replays that result (`Idempotent-Replayed: true`) instead of adding another entry, so each run in `lab7/audit-step4.txt` has exactly one write. If the key were made inside the loop, every retry would look like a new change and the duplicates would come back.

**How many requests did `inventory.py` send to read the devices, and why more than the number of pages?**
37 requests for 29 pages (286 devices, 10 per page) in `lab7/inventory.txt`. The 8 extra requests were retries: 4 after 503s and 4 after 429s. Every retry is a request, but only a success is a page. In Step 6 it took 45 requests, including 14 waits after 429 at 2 requests a second, and 2 resends after the token expired.

**What did you find in the OpenAPI document that you'd never have guessed?**
`GET /api/v1/devices` takes a `site` filter (`kl-hq`, `pj-dc`, `penang`, `johor`); `?site=penang` returns 71 devices with `X-Total-Count: 71`. `limit` can be at most 50 (default 20). `/api/v1/acl/entries/{id}` allows only GET and DELETE, so an ACL entry can't be edited in place. Reusing an `Idempotency-Key` with a *different* body is rejected with 422 rather than silently replayed.

## Answers (E4)

**1. How does `sync.py` decide what to change?**
It reads `GET /api/v1/vlans` and `GET /api/v1/acl/entries` first and compares them with the intent. For VLANs it compares by id. The fresh API holds 1 default, 10 users, 20 servers and 99 old-guest. VLAN 30 `archive` is in the intent and not on the API, so the plan says `+ create VLAN 30: archive`. VLAN 99 exists but is called `old-guest`, so the plan says `~ rename VLAN 99: mgmt`. A VLAN on the API that isn't in the intent would be `- delete VLAN`, except VLAN 1, which is never touched. ACL entries are compared field by field (action, src, dst, protocol, port, description) and in order, because order matters in an ACL. `sync.py` keeps the longest run of API entries that already match the start of the intent, deletes everything after it, and adds the rest of the intent in order. On a fresh API there are no entries, so the plan adds all seven, starting with `+ add ACL entry: deny 10.86.40.0/24 -> 10.86.99.0/24 any (guests-no-mgmt)`. On the second run every field matches, so nothing is kept for later and the plan is empty.

**2. For each kind of request, why is it safe to retry, or why isn't it retried?**
- **GET** only reads, so it can be repeated any number of times.
- **PUT `/vlans/{id}`** sets the VLAN to a complete value. Sending it twice leaves the same state as sending it once (201, then 200), so a lost reply or a 503 is simply resent.
- **DELETE** is idempotent in effect. If the first attempt was applied and its reply lost, the retry gets 404, which `sync.py` treats as done.
- **POST `/acl/entries`** isn't idempotent, so it is retried only because it carries an Idempotency-Key: a retry after a lost reply is replayed instead of applied twice.
- **POST `/auth/token`** creates nothing that matters; a second token is harmless.
- **Anything else** (400, 403, 404 on a non-DELETE, 405, 409, 422) stops the run with the error. These requests would fail the same way again.

**3. VLANs have PUT and ACL entries only have POST. How did that change the design, and how is each Idempotency-Key chosen?**
VLANs need no special care: PUT names the VLAN in the URL, so create and rename are the same idempotent request. ACL entries are created by POST and the server picks the id, so there is no URL to make idempotent, and there is no PUT to change an entry in place. A changed entry therefore becomes a delete plus an add, and because order matters, everything after the first difference is redone. Each planned add gets its own `uuid4()` key, made once when that step starts and reused for every retry of that step. A new key for every attempt would make each retry a different request, so a lost reply would produce a duplicate. The same key for every *run* would be worse in the other direction: after someone deleted the entry by hand, the next run's POST would be replayed from the server's memory, report success, and add nothing, so `sync.py` would never converge. The key has to identify one intended change, not the entry's content forever.

**4. What happens if two people run `sync.py` with different intents at the same moment? What would the API need to make that safe?**
Both read the state, both plan against what they read, and their writes interleave. One may rename VLAN 99 while the other deletes it; one may delete the ACL entries the other just added, then add its own. The result is a mix of the two intents, and each run's final check may report a mismatch, or report success just before the other run changes things again. The ACL is the worst case, because each run deletes everything after the first entry it doesn't recognise. To make it safe the API would need concurrency control. Version numbers or ETags with `If-Match` would make a write fail with 412 if the state changed since it was read. Better still would be a lock or a candidate-and-commit transaction, as NETCONF has, so that one run's whole plan is applied atomically or not at all.

**5. Where are the credentials, and how did you make sure no token or password is in the repository?**
`sync.py` and `inventory.py` read `LAB_USERNAME` and `LAB_PASSWORD` from the environment, and `retry_safe.py` reads `LAB_API_TOKEN`; none of them has a credential written in it. Tokens only ever live in memory or in a shell variable, and they expire. The only password-like strings in the folder are the course's published lab accounts (`netops`/`netops-pass`), in `labapi.py` itself and in the run commands, exactly as the handout gives them. The evidence files contain no tokens: the capture script keeps them in shell variables and never prints them. Before committing, `grep -rn "lab_[0-9a-f]\{32\}" .` finds nothing.

## Environment

All runs were made on 10 December 2026 (Malaysia time) with Docker 29 on Linux, using the `python:3.12` image for both containers (the client image also had `requests` and `pyyaml` installed, as in Step 0). `labapi.py`, `retry_naive.py` and the unfinished parts of `inventory.py` are the course files.
