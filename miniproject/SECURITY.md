# C6 Security: what could go wrong, and what we built

Scope: the Design 2 network (SW1 and SW2 as VXLAN edges, SW3 as the backup path; tenants
Startup and Research both on 10.80.10.0/24, Building on 10.80.30.0/24) and the controller
that runs intent → YANG check → plan → REST API apply → verify, plus C5's monitor and auto-fix.

Damage is rated by what one incident could do to the tenants:

- **High**: changes or breaks the network for every tenant, or lets one tenant read or reach another.
- **Medium**: takes one tenant or one function (monitoring, the auto-fix) down, or leaks information that makes a High attack easier.
- **Low**: a nuisance that is noticed and undone quickly.

## Threat list

| # | Source | What goes wrong | Damage | How likely in our setup | Protection |
| --- | --- | --- | --- | --- | --- |
| T1 | Leaked password | The controller's write password (`netops`) leaks: committed to the repo, in a screenshot, in the demo video, or left in a teammate's shell history. Whoever has it can log in and change VLANs and ACLs for every tenant. | **High** | High: four people and several scripts share one account | **Built (G1, G3, G5)**: clients get per-client tokens from the guard, never the controller password. The password stays inside the guard, read from the environment. |
| T2 | Leaked token | A client's token leaks, for example the monitor's, which runs all the time and is most often copied around. | High if it can write; Medium if it can only read | Medium | **Built (G2, G4, G6)**: scopes, so the monitor's token can only read. Tokens expire, and revoking one takes effect on its next request. |
| T3 | Attacker | Password or token guessing against the API. The controller API never slows it down (`evidence/c6/demo.txt` A2: 20 wrong passwords in a row, all plain 401s, then the right one works). | High, because success means T1 | Medium | **Built (G4)**: after 5 bad tokens in 60 s, the source is locked out for 60 s, even if it then shows a good token. |
| T4 | Attacker or mistake | The API is abused or flooded: a runaway teammate script in a loop, or a deliberate flood. With one shared account, everyone shares one rate budget, so the auto-fix's own change gets 429 (A3). | Medium: the auto-fix and deployments stall during an outage | High: loops with no sleep are a common bug | **Built (G3)**: a rate budget per client. The flooding client gets 429 and the others carry on (B3). |
| T5 | Attacker | Anyone who reaches the controller can use its lab and admin endpoints, for example `/api/v1/lab/chaos` to make it fail on purpose, or `/api/v1/auth/token` to try passwords. | High | Medium | **Built (G5)**: the guard exposes only the resource API. Login and lab controls answer 403 (B4). |
| T6 | Mistake | A wrong intent is applied: a typo in a VNI merges Startup and Research, or an ACL locks out management. | High (isolation) | Medium | Existing: the Week 8-style YANG gate in the controller pipeline (C1/C4) rejects intents that break the model before anything is planned. C5 also watches the data plane: a reply from the wrong tenant shows as `WRONG_TENANT` and raises an isolation alert. |
| T7 | Mistake | The auto-fix makes things worse: it flaps between paths, or moves traffic onto a broken backup. | High | Medium | **Built in C5**: limits L1–L8 in `autofix.py`, with tests. `evidence/c5` phase 7 shows a bad backup being rolled back and the auto-fix freezing. |
| T8 | Attacker | A device plugged into the underlay (for example a spare port on SW3) sends VXLAN packets carrying a tenant's VNI. VXLAN has no authentication, so the packets land inside that tenant. | High (isolation) | Low to Medium: needs physical or underlay access | **Not built here.** It needs filtering on the switches themselves, which is C2's network. Recommended: accept UDP/4789 on each VTEP only from the other VTEPs, and turn on reverse-path checks on access ports. |
| T9 | Attacker inside a tenant | ARP or MAC spoofing inside one tenant, which can steal that tenant's traffic. | Medium (one tenant) | Low | Not built. Tenants are separate VNIs, so the damage stays inside one tenant. |
| T10 | Mistake | Secrets end up in the repo: the guard's token file, `.env` files, or the controller password in a script. | High (becomes T1/T2) | Medium | **Built (G1)**: the token file stores only SHA-256 hashes, with mode 600, under `state/`, which git ignores. The monitor and guard read credentials from the environment. Lab passwords from Week 7 appear only in the demo scripts, marked as lab-only. |
| T11 | Attacker | The controller API itself goes down or refuses requests (DoS, crash). | Medium: no changes can be made, but the data plane keeps forwarding | Medium | C5 measures the data plane directly, not through the API, so it can still prove which tenants' services are online while the API refuses requests (`evidence/c5` phase 2). |

## What we built and demonstrated: the API guard (`security/api_guard.py`)

All clients (the monitor, the auto-fix, teammates' scripts) talk to the guard, never to the controller API directly.

| | Protection | Threats |
| --- | --- | --- |
| G1 | Per-client tokens, shown once, stored only as SHA-256 hashes (file mode 600, git-ignored). The controller password stays inside the guard, read from `GW_UPSTREAM_USER` / `GW_UPSTREAM_PASS`. | T1, T10 |
| G2 | Scopes: `read` tokens may only GET/HEAD; changes need a `write` token. | T2 |
| G3 | A rate budget per token (rate per second plus a burst). Requests over it get 429 + Retry-After and are not forwarded. | T4 |
| G4 | Lock-out: 5 bad tokens from one source within 60 s locks that source out for 60 s. Expiry on every token. | T2, T3 |
| G5 | Only the resource API is exposed: `/api/v1/auth/*` and `/api/v1/lab/*` answer 403. | T1, T5 |
| G6 | Revocation takes effect at once: the token file is re-read when it changes. | T2 |
| G7 | An audit line for every request, naming the client, never the token. | all: shows what happened |

### Demonstration (`python3 demo_c6.py`, output in `evidence/c6/demo.txt`)

The same attacks are run against the controller API without the guard, then with it:

| Step | Without the guard | With the guard |
| --- | --- | --- |
| Leaked credential tries to change the network | leaked `netops` password → POST VLAN 666 → **201** | the monitor's token (the one most likely to leak) → POST → **403** |
| Guessing | 20 wrong passwords → 20 × 401, then the right one → 200 | made-up tokens → 401 … then **429 lock-out**; even a real token from that source → 429 |
| Flood | 12 requests on the shared account → 429s, and then the auto-fix's change → **429** | teammate script flood → its own 429s; the auto-fix's PUT → **201**, the monitor's GET → **200** |
| Lab/admin endpoints | reachable | **403** |
| Expired or revoked token | (no per-client tokens) | **401**; revoked without restarting the guard |
| What reached the controller | everything | 1 write in the controller's audit: the auto-fix's PUT |

`tests/test_api_guard.py` checks each decision with a fake clock: missing, unknown and expired tokens, scope, rate and refill, separate buckets per client, lock-out and its expiry, revocation without restart, and that the token file holds no plaintext.

The C5 demo also runs the monitor through the guard with a read-only token (`evidence/c5/guard-audit.jsonl`). The guard itself logs in to the controller with the read-only `viewer` account there, so even the guard's own credential cannot change anything in that deployment.

## Limits of what was built

- The guard speaks plain HTTP. On a real network it needs TLS (or must listen only on the controller's own host, as in the stand-in). Otherwise tokens cross the network readable.
- Lock-outs and rate buckets live in memory, so restarting the guard clears them. A lock-out is per source address, so an attacker who controls many addresses can spread guesses across them. Tokens are 192 random bits, so guessing one is hopeless anyway; the lock-out mostly stops noise and buggy clients.
- The guard protects the controller API only. It does nothing against T8 (VXLAN injection on the underlay), which needs filtering on the switches (C2).
