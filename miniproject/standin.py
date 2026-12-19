#!/usr/bin/env python3
"""Stand-in emulation of group Design 2, built in Mininet from design2.yaml.

    sudo python3 standin.py design2.yaml          # build, start services, open the Mininet CLI

What it builds:
  - sw1, sw2, sw3 as Linux routers joined by the underlay links in the file. sw1 and sw2 are
    the VXLAN endpoints (VTEPs), each with its VTEP address on its loopback; sw3 is the backup
    path. Every node routes to every underlay subnet; the VTEP-to-VTEP route uses the primary
    path, which is what the auto-fix may swap for the backup.
  - for every tenant, on each VTEP that hosts it: bridge br<VNI>, VXLAN device vxlan<VNI>
    (local = own VTEP, remote = the other VTEP, UDP 4789), and the tenant's host ports.
    Because the VXLAN device names no underlay interface, tenant traffic follows the underlay
    route: changing that route moves every tenant between paths at once.
  - each tenant host with MAC 02:VV:VV:VV:00:XX (VNI in the middle, last address byte at the
    end, as in Week 6), so a learned MAC shows which tenant answered.
  - the tenant service (tenant_service.py) on each tenant's service host;
  - a host on SW3's spare port, standing for threat T8 in SECURITY.md (no demo uses it).

Nothing in monitor.py, autofix.py or security/ depends on this file: they only use
netadapter.py and design2.yaml.
"""
import ipaddress
import os
import shlex
import sys
from collections import deque

import yaml
from mininet.cli import CLI
from mininet.log import setLogLevel
from mininet.net import Mininet

HERE = os.path.dirname(os.path.abspath(__file__))


def load(path):
    with open(path) as f:
        return yaml.safe_load(f)


def mac_for(vni, ip):
    last = int(ipaddress.ip_address(ip)) & 255
    return f"02:{(vni >> 16) & 255:02x}:{(vni >> 8) & 255:02x}:{vni & 255:02x}:00:{last:02x}"


def vteps(spec):
    return {sw: v["vtep"] for sw, v in spec["underlay"]["switches"].items() if v and v.get("vtep")}


def underlay_links(spec):
    """[(a, a_ip/len, b, b_ip/len)], including the spare port."""
    links = [tuple(l) for l in spec["underlay"]["links"]]
    sp = spec["underlay"].get("spare_port")
    if sp:
        links.append((sp["switch"], sp["switch_addr"], sp["host"], sp["host_addr"]))
    return links


def routes(spec):
    """{node: {destination prefix: next hop}} for every underlay node.

    Shortest path by hop count to every link subnet and VTEP loopback that isn't directly
    connected; then the VTEP-to-VTEP routes are set to the primary path from the file.
    """
    links = underlay_links(spec)
    nbrs, owner = {}, {}
    for a, aip, b, bip in links:
        ai, bi = ipaddress.ip_interface(aip), ipaddress.ip_interface(bip)
        nbrs.setdefault(a, []).append((b, str(bi.ip)))
        nbrs.setdefault(b, []).append((a, str(ai.ip)))
        owner[str(ai.network)] = {a, b}
    for sw, ip in vteps(spec).items():
        owner[f"{ip}/32"] = {sw}
    table = {}
    for src in nbrs:
        # BFS: the first hop on a shortest path to every node.
        first, dist, q = {}, {src: 0}, deque([src])
        while q:
            n = q.popleft()
            for m, mip in nbrs[n]:
                if m not in dist:
                    dist[m] = dist[n] + 1
                    first[m] = mip if n == src else first[n]
                    q.append(m)
        table[src] = {}
        for prefix, nodes in owner.items():
            if src in nodes:
                continue
            best = min(nodes, key=lambda x: dist.get(x, 1 << 30))
            if best in first:
                table[src][prefix] = first[best]
    primary = spec["underlay"]["paths"]["primary"]
    vt = vteps(spec)
    for sw, nh in primary.items():
        for other, ip in vt.items():
            if other != sw:
                table[sw][f"{ip}/32"] = nh
    return table


def tenant_commands(spec, sw):
    """Commands that give VTEP sw its tenants (bridge, VXLAN device, host ports)."""
    vt = vteps(spec)
    peers = [ip for other, ip in vt.items() if other != sw]
    cmds = []
    for t in spec["tenants"]:
        here = [h for h, (where, _) in t["hosts"].items() if where == sw]
        if not here:
            continue
        vni, mtu = t["vni"], t["mtu"]
        cmds += [
            f"ip link add br{vni} type bridge mcast_snooping 0",
            f"ip link set br{vni} multicast off up",
            # remote = the one other VTEP (two edge VTEPs in Design 2). No 'dev': the underlay
            # route decides the path, which is what lets the auto-fix move tenants.
            f"ip link add vxlan{vni} type vxlan id {vni} local {vt[sw]} remote {peers[0]} dstport 4789 ttl 16",
            f"ip link set vxlan{vni} mtu {mtu} master br{vni} up",
        ]
        for h in here:
            cmds.append(f"ip link set {sw}-{h} mtu {mtu} master br{vni} up")
    return cmds


def build(spec, start_services=True):
    net = Mininet(controller=None, autoSetMacs=False, autoStaticArp=False)
    nodes = set()
    for a, _, b, _ in underlay_links(spec):
        nodes |= {a, b}
    for t in spec["tenants"]:
        nodes |= set(t["hosts"])
    for n in sorted(nodes):
        net.addHost(n, ip=None)
    for a, aip, b, bip in underlay_links(spec):
        net.addLink(a, b, intfName1=f"{a}-{b}", intfName2=f"{b}-{a}", params1={"ip": aip}, params2={"ip": bip})
    for t in spec["tenants"]:
        net_ = ipaddress.ip_network(t["network"])
        for h, (sw, ip) in t["hosts"].items():
            net.addLink(h, sw, intfName1=f"{h}-eth0", intfName2=f"{sw}-{h}",
                        params1={"ip": f"{ip}/{net_.prefixlen}"})
    net.start()

    umtu = spec["underlay"]["mtu"]
    for n in sorted(nodes):
        net.get(n).cmd("sysctl -qw net.ipv6.conf.all.disable_ipv6=1 net.ipv6.conf.default.disable_ipv6=1")
    for sw in spec["underlay"]["switches"]:
        node = net.get(sw)
        node.cmd("sysctl -qw net.ipv4.ip_forward=1")
        for intf in node.intfList():
            if intf.name != "lo":
                node.cmd(f"ip link set {intf.name} mtu {umtu}")
    for sw, ip in vteps(spec).items():
        net.get(sw).cmd(f"ip addr add {ip}/32 dev lo")
    for node, tbl in routes(spec).items():
        for prefix, nh in tbl.items():
            net.get(node).cmd(f"ip route replace {prefix} via {nh}")
    for t in spec["tenants"]:
        for h, (sw, ip) in t["hosts"].items():
            net.get(h).cmd(f"ip link set {h}-eth0 down; ip link set {h}-eth0 address {mac_for(t['vni'], ip)} "
                           f"mtu {t['mtu']}; ip link set {h}-eth0 up")
    for sw in vteps(spec):
        for c in tenant_commands(spec, sw):
            out = net.get(sw).cmd(c).strip()
            if out:
                print(f"{sw}: {c}\n    {out}")

    if start_services:
        svc = os.path.join(HERE, "tenant_service.py")
        for t in spec["tenants"]:
            s = t.get("service")
            if s:
                net.get(s["host"]).cmd(
                    f"python3 {shlex.quote(svc)} --tenant {t['name']} --vni {t['vni']} --host {s['host']} "
                    f"--port {s['port']} >/tmp/svc-{t['name']}.log 2>&1 &")
    return net


def describe(spec):
    lines = ["Design 2 stand-in:"]
    for sw, ip in vteps(spec).items():
        lines.append(f"  VTEP {sw} {ip}")
    for t in spec["tenants"]:
        hs = ", ".join(f"{h} {ip} on {sw}" for h, (sw, ip) in t["hosts"].items())
        lines.append(f"  tenant {t['name']} VNI {t['vni']} {t['network']}: {hs}")
    return "\n".join(lines)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: sudo python3 standin.py design2.yaml")
    spec = load(sys.argv[1])
    setLogLevel("info")
    net = build(spec)
    print(describe(spec))
    print("Monitor it from another terminal:  sudo python3 monitor.py design2.yaml")
    CLI(net)
    net.stop()
