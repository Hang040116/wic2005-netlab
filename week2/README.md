# Week 2: network from data

Published page: <https://hang040116.github.io/wic2005-netlab/>

`topology.yaml` describes three Linux bridges, six hosts, and their links. `build_topo.py` validates IPv4 and IPv6 addresses, duplicate addresses, and link endpoints before starting Mininet. `make_page.py` reads the same topology and writes the published page to `../docs/index.html`. `topology.json` is the same model in a second serialisation.

Run from this folder, inside the [course Mininet container](https://firdaussahran.github.io/wic2005/weeks/week-02/#lab):

```sh
docker run -it --rm --privileged -v "${PWD}:/lab" -w /lab firdaussahran/netlab-mininet:1.0
python3 build_topo.py topology.yaml
python3 make_page.py topology.yaml
```

`bad.yaml` deliberately duplicates both IP versions and names a missing switch. Its error output is in `evidence/check.txt` (`capture_checks.sh` records it). Other evidence files, captured by `capture_week2.sh`, record reachability, neighbour discovery, bridge learning, and IPv6 Duplicate Address Detection.
