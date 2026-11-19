#!/usr/bin/env python3
"""Run inside the privileged course container; save real outputs, fail on unexpected results."""
from pathlib import Path
import datetime
import json
import time
from build_overlay import build, load, plan, check_mtu, check_spec
from mininet.log import setLogLevel

E = Path('evidence6')
E.mkdir(exist_ok=True)
setLogLevel('warning')

def run(net, node, command, f):
    f.write(f'\n$ {node} {command}\n'); f.flush()
    output = net.get(node).cmd(command)
    f.write(output); f.flush()
    return output

def fresh(path, action):
    spec = load(path)
    assert not check_spec(spec)
    net, _ = build(spec)
    try:
        action(net, spec)
    finally:
        net.stop()

def overlay(net, spec):
    with (E/'flood.txt').open('w') as f:
        run(net,'edge1','bridge fdb show dev vxlan3186',f)
        run(net,'edge3','timeout 5 tcpdump -l -n -e -i edge3-eth0 udp port 4789 > /tmp/w6-flood.txt 2>&1 &',f)
        time.sleep(1)
        assert ', 0% packet loss' in run(net,'edit1','ping -c 2 -W 1 10.86.60.11',f)
        time.sleep(5)
        run(net,'edge3','cat /tmp/w6-flood.txt',f)
        run(net,'edge1','bridge fdb show dev vxlan3186',f)
        run(net,'edge3','bridge fdb show dev vxlan3186',f)
    with (E/'isolation.txt').open('w') as f:
        run(net,'store2','timeout 5 tcpdump -l -n -e -i store2-eth0 > /tmp/w6-isolation.txt 2>&1 &',f)
        time.sleep(1)
        assert ', 0% packet loss' in run(net,'edit1','ping -c 3 -W 1 10.86.60.11',f)
        run(net,'edit1','ip neigh show 10.86.60.11',f)
        time.sleep(5)
        capture = run(net,'store2','cat /tmp/w6-isolation.txt',f)
        assert '0 packets captured' in capture
        assert ', 0% packet loss' in run(net,'store1','ping -c 2 -W 1 10.86.60.11',f)
        run(net,'store1','ip neigh show 10.86.60.11',f)
        # Probe each foreign MAC explicitly, bypassing the ambiguity of overlapping IPs.
        for src, target in [('edit1','store2'), ('store1','edit2')]:
            v = plan(spec)['vms'][target]
            run(net,src,f"ip neigh replace {v['ip']} lladdr {v['mac']} nud permanent dev {src}-eth0",f)
            out=run(net,src,f"ping -c 2 -W 1 {v['ip']}",f)
            assert '100% packet loss' in out
            run(net,src,f"ip neigh del {v['ip']} dev {src}-eth0",f)
    with (E/'reachability.txt').open('w') as f:
        p=plan(spec)
        for t in spec['tenants']:
            for src,_ in t['vms']:
                for dst,_ in t['vms']:
                    if src!=dst:
                        assert ', 0% packet loss' in run(net,src,f"ping -c 1 -W 1 {p['vms'][dst]['ip']}",f)

def measure(net,spec,filename,label,sizes):
    with (E/filename).open('a') as f:
        f.write(f'\n== {label}\n')
        run(net,'edit1','ip -o link show edit1-eth0',f)
        run(net,'edge1','ip -d link show vxlan3186',f)
        run(net,'edge2','ip -o link show edge2-eth0',f)
        run(net,'edit1','ping -c 2 -W 1 10.86.60.11',f)
        for size in sizes:
            run(net,'edit1',f'ping -M do -c 2 -W 1 -s {size} 10.86.60.11',f)
        run(net,'edit2','iperf3 -s -D',f)
        run(net,'edit1','timeout 20 iperf3 -c 10.86.60.11 -t 5',f)
        run(net,'edit2','pkill iperf3',f)

if __name__=='__main__':
    (E/'environment.txt').write_text('Captured by Codex running the actual course container, not a student manual run.\nUTC: '+datetime.datetime.now(datetime.timezone.utc).isoformat()+'\n')
    for n in ['blackhole.txt','fixes.txt']:(E/n).write_text('')
    fresh('overlay.yaml',overlay)
    fresh('blackhole.yaml',lambda n,s:measure(n,s,'blackhole.txt','unsafe 1500/1500, forced build',[56,1472,1422,1423,1426,1427]))
    fresh('mtu_a.yaml',lambda n,s:measure(n,s,'fixes.txt','fix A: tenant 1450 / underlay 1500',[1422,1423]))
    fresh('mtu_b.yaml',lambda n,s:measure(n,s,'fixes.txt','fix B: tenant 1500 / underlay 9000',[1472,1473]))
    print('Captured all four fresh networks successfully.')
