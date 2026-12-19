# Mini-project: C5 Monitoring and auto-fix, C6 Security

Yuhang's part of the group mini-project. Teammates' parts: Ayu C1 + C4, sabirah C2 (the real network), mirr C3.

The group's Design 2: SW1 and SW2 are the VXLAN edges, and SW3 is the backup path between them. Startup and Research both use 10.80.10.0/24 (hosts .10 and .50), and Building uses 10.80.30.0/24. A controller runs intent → YANG check → plan → REST API apply → verify. C5 adds monitoring and an automatic fix. C6 adds a threat list and a protection.

C5 and C6 are built against a **stand-in**: a Mininet emulation of Design 2 (`standin.py`). They reach the network only through `netadapter.py`, so they can be moved onto sabirah's C2 network later (see the last section).

```
miniproject/
├── design2.yaml            the topology as data: switches, links, paths, tenants, controller API
├── standin.py              builds design2.yaml in Mininet (the stand-in for C2)
├── tenant_service.py       each tenant's service: answers with its tenant's name
├── netadapter.py           the only interface to a network: MininetAdapter, ExecAdapter
├── monitor.py              C5 measurements, dashboard, run loop (optionally with the auto-fix)
├── dashboard_template.html the dashboard page monitor.py fills in
├── autofix.py              C5 automatic fix with limits L1-L8
├── SECURITY.md             C6 threat list and what was built
├── security/api_guard.py   C6 protection: token auth + rate limiting in front of the REST API
├── demo_c5.py, demo_c6.py  the demonstrations that produced evidence/
├── tests/                  36 unit tests: every auto-fix limit, every guard decision, helpers
└── evidence/               c5/ (7-phase run), c6/ (attacks without and with the guard), tests.txt
```

## Run it

You need Linux with root, Mininet 2.3, iproute2, iptables, bridge-utils, Python 3 with PyYAML. Week 7's `labapi.py` serves as the controller API. In the course container:

```sh
apt-get install -y mininet bridge-utils iptables iproute2 iputils-ping python3-yaml
cd miniproject
python3 -m unittest discover -s tests -v       # 36 tests, no network needed
sudo python3 demo_c5.py design2.yaml           # ~2 min: writes evidence/c5/
python3 demo_c6.py                             # ~10 s: writes evidence/c6/
```

To demo it by hand (for the video):

```sh
# terminal 1: the network
sudo python3 standin.py design2.yaml
# terminal 2: the controller API and the guard
python3 ../week7/labapi.py --id 3186 --port 8000 --rate 100 &
python3 security/api_guard.py issue --tokens state/tokens.json --name monitor --scope read   # prints the token once
GW_UPSTREAM_USER=viewer GW_UPSTREAM_PASS=viewer-pass \
  python3 security/api_guard.py serve --tokens state/tokens.json --upstream http://127.0.0.1:8000 --port 8443 &
# terminal 3: the monitor with the auto-fix; open state/dashboard.html in a browser
sudo MON_API_TOKEN=<token from above> python3 monitor.py design2.yaml --autofix
# back in terminal 1, break the primary link without taking it down:
mininet> sw1 iptables -I OUTPUT -o sw1-sw2 -j DROP; iptables -I INPUT -i sw1-sw2 -j DROP
```

## C5: measurements

Every round (2 s), `monitor.py` takes these from the running network. Every measurement is per tenant, because Startup and Research share 10.80.10.50.

| # | Measurement | How | Why it is useful |
| --- | --- | --- | --- |
| 1 | Loss and round-trip time inside each tenant | ping from the tenant's .10 (on SW1) to its .50 (on SW2), run inside the tenant's own host. The MAC that replied is recorded; its middle bytes are the VNI. | shows whether each tenant's overlay works, and proves which tenant replied |
| 2 | Each tenant's service | HTTP GET to the tenant's service. The reply names its tenant, so the result is ONLINE, REFUSING (the server answers with an error: the application's fault), UNREACHABLE (no answer: the network's fault) or WRONG_TENANT (another tenant's server answered: isolation is broken). | tells a network fault from an application fault |
| 3 | Traffic per tenant | bytes/s through each tenant's `vxlan<VNI>` device on both VTEPs | who is using the network, and who stopped |
| 4 | The underlay | which path each VTEP's route to the other VTEP uses, whether each allowed path answers (each VTEP pings its next hop on it), and bytes/s on every link | where the overlay actually runs, and whether the backup is usable |
| 5 | The controller's REST API | three read-only requests through the C6 guard, with a read-only token: OK, DEGRADED, REFUSING or DOWN | the control plane's health, kept separate from the data plane |

Each round is one JSON line (`evidence/c5/monitor.jsonl`) and redraws the dashboard (`evidence/c5/dashboard.html`; screenshot `dashboard.png`). The dashboard shows a status tile and card for each tenant. It also has four charts with hover details (RTT per tenant, service state per tenant, traffic per tenant, traffic per underlay link), the auto-fix's decisions, and a table view of every round.

## C5: the automatic fix

**The problem:** a "grey" failure on the SW1–SW2 link. The link stays up, so routing keeps using it, but packets are lost (a dying optic or a bad cable). Every tenant goes dark and nothing reroutes.

**The fix:** point both VTEPs' routes to each other at the backup next hop via SW3, then move back once the primary has recovered. Because the VXLAN devices name no underlay interface, this one route change moves every tenant.

**The limits:** these keep the fix from making things worse. Each is in `autofix.py` and has its own test in `tests/test_autofix.py`.

| | Limit | Shown in evidence |
| --- | --- | --- |
| L1 | It can only choose between the paths listed in `design2.yaml`. It never touches tenants, addresses or firewalls, and never deletes anything. | routes before/after in `autofix.jsonl` |
| L2 | It acts only after 3 rounds in a row in which **every** tenant fails **and** the path's own check fails. One tenant failing, or an application refusing, raises an alert and changes nothing. | phase 3 |
| L3 | It moves only to a path that answers now. | phase 6 |
| L4 | After a change, the tenants must recover within 3 rounds. If they don't, it puts the old path back and freezes. | phases 4, 5 (verified), 7 (rollback) |
| L5 | At least 20 s between changes, at most 3 per hour. When the budget is used up, it freezes. | phase 5 (`held: cooldown`), unit test for flapping |
| L6 | It fails back only after the primary has passed 5 checks in a row. | phase 5 |
| L7 | `--dry-run` decides and changes nothing. While the kill-switch file `/tmp/autofix-disabled` exists, it does nothing. Once frozen, it stays frozen until a person restarts it. | phase 7, unit tests |
| L8 | Every decision is logged with its reason and the routes read back from the network. | `autofix.jsonl` |

### Evidence: `evidence/c5/run.txt` (47 rounds)

| Phase | What was done | What the monitor and the auto-fix did |
| --- | --- | --- |
| 1 baseline | nothing | all three services ONLINE, each answered by its own tenant; RTT ≈ 0.05 ms |
| 2 API refusing | the controller API set to fail 90% of requests | API **REFUSING** (503 503 503) while Startup, Research and Building stay **ONLINE**. Each reply names its tenant and the MACs carry VNIs 8010/8020/8030. Auto-fix does nothing: the data plane is fine. |
| 3 Building refuses | Building's service answers 503 | Building REFUSING, network reachable → `alert: application fault, no network change` |
| 4 grey failure | SW1–SW2 drops everything, link stays up | watching 1/3, 2/3 → **failover** (routes 10.80.0.2/.1 → 10.80.0.6/.9) → **verified** one round later; traffic moves from link sw1-sw2 to sw1-sw3 |
| 5 repaired | the link is fixed | primary healthy 1/5 … 5/5 → `held: cooldown` twice → **failback** → verified |
| 6 both paths bad | SW1–SW2 and SW1–SW3 both drop | `alert: primary failing and no other path answers: no safe change` |
| 7 bad backup | SW3 stops forwarding while its links still answer, then the primary fails again | failover → tenants still down for 3 rounds → **rollback** to primary → **frozen**: needs a person |

### The curveball: prove which tenant's service stayed online while the API refuses requests

Phase 2 shows this. The monitor measures the data plane directly, from inside each tenant, never through the controller API. So while the API answered 503 to every read, each round still recorded:

- the service reply's own tenant name (`"served_by": "startup"` / `"research"`), and
- the MAC that answered the ping: 02:00:1f:**4a**:00:32 is VNI 8010 (Startup) and 02:00:1f:**54**:00:32 is VNI 8020 (Research), even though both are 10.80.10.50.

## C6: security

See [SECURITY.md](SECURITY.md) for the threat list (eleven threats from attackers, mistakes and leaked passwords, each with how much damage it could do) and for the protection built: a guard in front of the controller REST API with per-client tokens, scopes, a rate limit per client, lock-out of guessing, revocation and an audit log.

`evidence/c6/demo.txt` runs the same attacks without and with the guard. Two examples:

- Without the guard, a leaked password changes the network (201), and a flood on the shared account blocks the auto-fix (429).
- With the guard, the leaked monitor token gets 403, the flooding client is cut off on its own, and the auto-fix's change still goes through (201).

## Moving to the C2 network

Nothing outside `standin.py` knows about Mininet. To point C5/C6 at sabirah's network:

1. Write its real names and addresses into a copy of `design2.yaml`: VTEP addresses, the next hops of the primary and backup paths, and each tenant's hosts and VNI.
2. Choose how to run a command on its nodes and pass it as `--exec`, e.g. `--exec "docker exec {node}"` or `--exec "ssh admin@{node}"`. If the C2 node names differ, use `ExecAdapter(prefix, names={...})`. The nodes need `ip`, `ping` and `python3`.
3. Tenant services must say which tenant they belong to (`tenant_service.py` does). Otherwise the monitor can still show reachability and MACs, but not WRONG_TENANT.
4. Set `controller_api.url` to the guard in front of C1/C4's controller API, issue the monitor a read token, and issue the controller pipeline a write token.

If C2 uses a different way to steer the underlay (OSPF costs, or a REST call to the controller), change `NetworkAdapter.set_route`/`route_nexthop`. The auto-fix's decisions and limits stay the same.

## Who did what

The code, tests, evidence runs and these documents were written with Claude (Claude Code) on 2026-12-19. The evidence in `evidence/` was produced by Claude running `demo_c5.py` and `demo_c6.py` in a cloud Linux container (Ubuntu 24.04, kernel 6.18, Mininet 2.3.0), not in the course container and not by Yuhang by hand. The final `demo_c5.py` run used the committed code. The "by hand" steps above were also run once, scripted: a separate monitor process reached the stand-in through `mnexec`, read the API through the guard with a read token, and after the fault was typed into the Mininet CLI it failed over and verified. Before submission, Yuhang should rerun both demos in the course environment, check that the results match, and declare this use on the AI Declaration Form.
