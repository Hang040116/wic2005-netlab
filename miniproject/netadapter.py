"""The one interface between C5/C6 code and a running network.

monitor.py, autofix.py and security/vtep_guard.py never touch Mininet directly. They ask an
adapter to run a command on a named node (a switch or a tenant host from design2.yaml) and
read the answer. Everything else they need (which tenant a host is in, which VNI, which next
hop is the backup) comes from the design file.

Two adapters are provided:

  MininetAdapter(net)          the stand-in: runs commands with Mininet's node.cmd()
  ExecAdapter("docker exec {node}")
                               any network whose nodes can be reached by a command prefix,
                               e.g. "docker exec {node}", "ip netns exec {node}",
                               "ssh admin@{node}". This is how to point C5/C6 at the C2 network.

An adapter for the C2 network only has to implement run(); the higher-level helpers below
are written on top of it and expect a Linux node with iproute2 (ip, bridge), ping, python3
and iptables, which is what the stand-in uses too.
"""
import base64
import json
import re
import shlex
import subprocess


class NetworkAdapter:
    """Base class: subclasses implement run(node, cmd) -> stdout (str)."""

    def run(self, node, cmd, timeout=15):
        raise NotImplementedError

    # ---------- data plane probes ----------
    def ping(self, node, dst, count=3, interval=0.2, wait=1, size=None, dont_fragment=False):
        """Ping dst from node. Returns {"sent", "received", "loss", "rtt_ms"} (rtt None if no reply)."""
        opts = f"-n -q -c {count} -i {interval} -W {wait}"
        if size:
            opts += f" -s {size}"
        if dont_fragment:
            opts += " -M do"
        out = self.run(node, f"ping {opts} {shlex.quote(dst)} 2>&1", timeout=count * (interval + wait) + 5)
        return parse_ping(out, count)

    def http_get(self, node, url, timeout=2.0):
        """GET url from inside node. Returns {"status", "body", "ms", "error"}."""
        code = (
            "import json,sys,time,urllib.request,urllib.error\n"
            "t=time.time();r={'status':None,'body':None,'error':None}\n"
            "try:\n"
            f" x=urllib.request.urlopen({url!r},timeout={timeout});r['status']=x.status;r['body']=x.read(2000).decode('utf-8','replace')\n"
            "except urllib.error.HTTPError as e:\n"
            " r['status']=e.code;r['body']=e.read(2000).decode('utf-8','replace')\n"
            "except Exception as e:\n"
            " r['error']=type(e).__name__+': '+str(getattr(e,'reason',e))\n"
            "r['ms']=round((time.time()-t)*1000,1);print(json.dumps(r))\n"
        )
        # One line, so shells that echo continuation prompts (Mininet's) don't garble the output.
        one_line = f"import base64;exec(base64.b64decode('{base64.b64encode(code.encode()).decode()}'))"
        out = self.run(node, f"python3 -c {shlex.quote(one_line)}", timeout=timeout + 5)
        try:
            return json.loads(out.strip().splitlines()[-1])
        except (ValueError, IndexError):
            return {"status": None, "body": None, "error": f"probe failed: {out.strip()[:200]}", "ms": None}

    def neighbour_mac(self, node, ip):
        """The MAC address node has learned for ip (after a ping), or None."""
        out = self.run(node, f"ip -4 neigh show {shlex.quote(ip)}")
        m = re.search(r"lladdr ([0-9a-f:]{17})", out)
        return m.group(1) if m else None

    # ---------- counters ----------
    def counters(self, node, ifname):
        """rx/tx bytes, packets and drops of one interface, from /sys/class/net."""
        names = ["rx_bytes", "tx_bytes", "rx_packets", "tx_packets", "rx_dropped", "tx_dropped"]
        cmd = " ".join(f"cat /sys/class/net/{shlex.quote(ifname)}/statistics/{n};" for n in names)
        vals = self.run(node, cmd + " true").split()
        if len(vals) != len(names):
            return None
        return dict(zip(names, map(int, vals)))

    # ---------- underlay routing ----------
    def route_nexthop(self, node, dst):
        """The next hop node currently uses for dst (a /32), or None."""
        out = self.run(node, f"ip -4 route show {shlex.quote(dst)}/32")
        m = re.search(r"via (\S+)", out)
        return m.group(1) if m else None

    def set_route(self, node, dst, nexthop):
        """Point node's route for dst/32 at nexthop. Returns the command's output ('' = OK)."""
        return self.run(node, f"ip -4 route replace {shlex.quote(dst)}/32 via {shlex.quote(nexthop)} 2>&1").strip()

    # ---------- firewall (C6) ----------
    def iptables(self, node, args):
        return self.run(node, f"iptables {args} 2>&1").strip()


def parse_ping(out, count):
    m = re.search(r"(\d+) packets transmitted, (\d+) received", out)
    sent, recv = (int(m.group(1)), int(m.group(2))) if m else (count, 0)
    rtt = re.search(r"= [\d.]+/([\d.]+)/", out)
    return {
        "sent": sent,
        "received": recv,
        "loss": round(1 - recv / sent, 3) if sent else 1.0,
        "rtt_ms": float(rtt.group(1)) if rtt and recv else None,
    }


class MininetAdapter(NetworkAdapter):
    """The stand-in emulation: nodes are Mininet hosts, commands run with node.cmd()."""

    def __init__(self, net):
        self.net = net

    def run(self, node, cmd, timeout=15):
        # Mininet's cmd() has no timeout; every probe above passes its own (-W, timeout=).
        return self.net.get(node).cmd(cmd)


class ExecAdapter(NetworkAdapter):
    """Any network reachable by a command prefix, e.g. ExecAdapter("docker exec {node}")."""

    def __init__(self, prefix, names=None):
        self.prefix = prefix
        self.names = names or {}  # design2.yaml name -> the real node's name, if they differ

    def run(self, node, cmd, timeout=15):
        real = self.names.get(node, node)
        fields = {"node": real}
        if "{pid}" in self.prefix:  # a running Mininet: "mnexec -a {pid}" enters the node's namespaces
            fields["pid"] = mininet_pid(real)
            if fields["pid"] is None:
                return f"no running Mininet node called {real}"
        full = shlex.split(self.prefix.format(**fields)) + ["sh", "-c", cmd]
        try:
            p = subprocess.run(full, capture_output=True, text=True, timeout=timeout)
            return p.stdout + p.stderr
        except subprocess.TimeoutExpired:
            return ""


def mininet_pid(node):
    """PID of a running Mininet host's shell (Mininet starts it as 'bash ... mininet:<node>')."""
    p = subprocess.run(["pgrep", "-f", f"mininet:{node}$"], capture_output=True, text=True)
    pids = p.stdout.split()
    return pids[0] if pids else None


def adapter_from_args(exec_prefix):
    """The adapter monitor.py / autofix.py use when run on their own (not inside demo.py)."""
    return ExecAdapter(exec_prefix or "mnexec -a {pid}")
