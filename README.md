# WIC2005 Programmable Networks lab portfolio

This repository holds the Week 2 and Week 3 assignments for student ID suffix 3186. The full student ID is not stored here.

## Week 2: network from data

`topology.yaml` describes three Linux bridges, six hosts, and their links. `build_topo.py` validates IPv4 and IPv6 addresses, duplicate addresses, and link endpoints before starting Mininet. `make_page.py` reads the same topology and produces `docs/index.html`. `topology.json` is the same model in a second serialisation.

Run inside the [course Mininet container](https://firdaussahran.github.io/wic2005/weeks/week-02/#lab):

```sh
docker run -it --rm --privileged -v "${PWD}:/lab" -w /lab firdaussahran/netlab-mininet:1.0
python3 build_topo.py topology.yaml
python3 make_page.py topology.yaml
```

`bad.yaml` deliberately duplicates both IP versions and names a missing switch. Its error output is in `evidence/check.txt`. Other evidence files record reachability, neighbour discovery, bridge learning, and IPv6 Duplicate Address Detection.

## Week 3: routed network from data

`network.yaml` describes four routers in a ring, with one host on each LAN. The two LANs in `10.86.32.0/23` are reached through summary routes. `build_routed.py` checks all host-to-host paths for missing routes and loops before it builds. `make_page3.py` produces `docs/week3/index.html` from the same data.

```sh
python3 build_routed.py network.yaml
python3 make_page3.py network.yaml
```

`loop.yaml` and `missing.yaml` are negative cases. The outputs in `evidence3/check.txt` show that both fail before the network is built. The other files in `evidence3/` record live routing tables, traces, summary lookups, and a link failure.


## Week 6: tenant overlays and MTU design

`overlay.yaml` describes four hypervisors and seven VMs in two tenants, studio (VNI 3186)
and archive (VNI 3286), both using `10.86.60.0/24`. `build_overlay.py` extends the course
starter with generated tenant bridges, VTEPs and membership-specific flood lists, and
rejects MTU plans that cannot carry an inner IP packet plus 50 bytes of IPv4 VXLAN overhead.
`blackhole.yaml` is the unsafe case; `mtu_a.yaml` and `mtu_b.yaml` are the two fixes.
The selected design uses tenant MTU 1450 on underlay MTU 1500.

Inside the privileged course container:

```sh
python3 verify_week6.py
python3 build_overlay.py blackhole.yaml > evidence6/check.txt 2>&1  # expected refusal
python3 capture_week6.py
python3 make_page6.py overlay.yaml
```

`capture_week6.py` starts each network fresh, records flood-and-learn before other traffic,
checks isolation (including foreign-MAC probes), all 18 directed within-tenant pairs,
and measures the black hole and both fixes. Evidence in `evidence6/` is actual command
output from Codex-operated runs in the course Docker image on 19 November 2026.
The capture environment is documented in `evidence6/environment.txt`. Throughput is a
single-host virtual lab measurement, not a physical data centre capacity claim.

Course starter files and questions: [Week 6 assignment](https://firdaussahran.github.io/wic2005/weeks/week-06/#assignment--overlay-your-own-data-centre).
`make_page6.py` is the supplied generator, extended to include the extra verification evidence.

## AI use

Week 2 and Week 3: ChatGPT Codex helped propose designs and draft/refine code, capture
scripts, page text and explanations. The student reviewed and selected those designs
and personally reran their evidence capture scripts on 30 October 2026.

Week 6 (Level 3, Open): ChatGPT Codex proposed the studio/archive design, implemented
`tenant_commands()` and `check_mtu()` in the course starter, wrote verification and
capture scripts, operated the course container to collect actual outputs, and drafted
and checked the webpage analysis. These Week 6 runs were performed by Codex, not
manually by the student. The student must review the design, code and results and be
able to explain and defend the submitted work. This README disclosure accompanies,
and does not replace, the university's official AI Declaration Form.
