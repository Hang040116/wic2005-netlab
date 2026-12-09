# Week 3: routed network from data

Published page: <https://hang040116.github.io/wic2005-netlab/week3/>

`network.yaml` describes four routers in a ring, with one host on each LAN. The two LANs in `10.86.32.0/23` are reached through summary routes. `build_routed.py` checks all host-to-host paths for missing routes and loops before it builds. `make_page3.py` writes the published page to `../docs/week3/index.html` from the same data.

Run from this folder, inside the course Mininet container:

```sh
python3 build_routed.py network.yaml
python3 make_page3.py network.yaml
```

`loop.yaml` and `missing.yaml` are negative cases. The outputs in `evidence3/check.txt` (from `capture_checks.sh`) show that both fail before the network is built. The other files in `evidence3/`, captured by `capture_week3.sh`, record live routing tables, traces, summary lookups, and a link failure.
