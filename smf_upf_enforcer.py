"""
smf_upf_enforcer.py -- stands in for the SMF/UPF's N4-driven enforcement.

The ONLY process in this rewrite that touches tc/iptables. It runs UNNAMESPACED
in the root network namespace (upfgtp only exists there) and is called over
HTTP by the PCF (which lives in ns_cp) via the veth's host-side IP. This
mirrors the real split: PCF makes the policy decision, SMF/UPF enforces it on
the data plane -- PCF never issues a tc command itself.

  POST /enforce  {"ip": str, "rate_mbps": float, "ceil_mbps": float}
  POST /revert   {"ip": str}

FIXED (previous version classified on --dport <UE's registry port>, but real
shuttle/xr/drone traffic always targets SINK_PORT with a random ephemeral
source port -- that rule never matched a single real packet, confirmed via
`tc -s class show`: 100% of traffic fell through to the default class,
0 bytes on every per-UE class, regardless of any PCF decision). The only
identifier actually present and unique per UE on the wire is the source IP
(each UE has its own dedicated uesimtunX address) -- classification is now
`-s <uesimtun_ip>` instead of `--dport <port>`.

Known gotchas, deliberately handled here:
  - iptables -j MARK is NOT a terminal target -- every MARK rule needs an
    explicit -j RETURN in the same chain, or a later rule silently
    overwrites the mark.
  - tc classid minors are parsed as HEX, but the fw-filter "handle" (which
    must equal the iptables mark value) is parsed as DECIMAL. Mixing these
    up is a common source of silent misclassification. This script keeps
    them deliberately distinct: MARK/handle = the IP's last octet (decimal,
    1-254, unique within the 10.60.0.0/24 UE pool), classid = a small
    sequentially-assigned hex index -- never the same number space.
"""
import os
import subprocess
from common import JsonHandler, serve, CP_HOST_IP, UPF_ENFORCER_PORT, CELL_CAPACITY_MBPS, now_str

DEFAULT_CEIL_MBPS = float(os.environ.get("DEFAULT_CEIL_MBPS_OVERRIDE", CELL_CAPACITY_MBPS))

IFACE = "upfgtp"
ROOT_HANDLE = "1:"
TOP_CLASS = "1:1"
DEFAULT_CLASS = "1:30"  # unclassified / demoted traffic falls back here

IP_TO_CLASSID = {}  # uesimtun_ip -> "1:<hex>", assigned on first /enforce for that IP
_next_class_index = [0x40]


def run(cmd, check=True):
    print(f"[{now_str()}] [enforcer] $ {cmd}")
    result = subprocess.run(cmd, shell=True, capture_output=True, text=True)
    if check and result.returncode != 0:
        print(f"[enforcer]   -> rc={result.returncode} stderr={result.stderr.strip()}")
    return result


def _mark_for(ip):
    """Small stable integer derived from the IP's last octet -- unique
    within the UE pool, deliberately kept in a different number space from
    classid hex values (see module docstring)."""
    return int(ip.split(".")[-1])


def setup_bottleneck():
    run(f"tc qdisc del dev {IFACE} root", check=False)
    run(f"tc qdisc add dev {IFACE} root handle {ROOT_HANDLE} htb default 30")
    run(f"tc class add dev {IFACE} parent {ROOT_HANDLE} classid {TOP_CLASS} "
        f"htb rate {CELL_CAPACITY_MBPS}mbit ceil {CELL_CAPACITY_MBPS}mbit")
    run(f"tc class add dev {IFACE} parent {TOP_CLASS} classid {DEFAULT_CLASS} "
        f"htb rate 1mbit ceil {DEFAULT_CEIL_MBPS}mbit")
    run(f"tc qdisc add dev {IFACE} parent {DEFAULT_CLASS} fq_codel")

    run("iptables -t mangle -N QOD_MARK", check=False)
    run("iptables -t mangle -F QOD_MARK")
    chk = run(f"iptables -t mangle -C POSTROUTING -o {IFACE} -j QOD_MARK", check=False)
    if chk.returncode != 0:
        run(f"iptables -t mangle -A POSTROUTING -o {IFACE} -j QOD_MARK")
    print("[enforcer] bottleneck ready: "
          f"{IFACE} capacity={CELL_CAPACITY_MBPS}Mbit, default class={DEFAULT_CLASS}")


def _classid_for(ip):
    if ip not in IP_TO_CLASSID:
        IP_TO_CLASSID[ip] = f"1:{_next_class_index[0]:x}"
        _next_class_index[0] += 1
    return IP_TO_CLASSID[ip]


def enforce(ip, rate_mbps, ceil_mbps):
    classid = _classid_for(ip)
    class_minor = classid.split(":")[1]
    mark = _mark_for(ip)

    exists = run(f"tc class show dev {IFACE} classid {classid}", check=False)
    verb = "change" if class_minor in exists.stdout else "add"
    run(f"tc class {verb} dev {IFACE} parent {TOP_CLASS} classid {classid} "
        f"htb rate {max(rate_mbps, 0.1)}mbit ceil {max(ceil_mbps, rate_mbps, 0.1)}mbit")

    run(f"tc filter del dev {IFACE} parent {ROOT_HANDLE} protocol ip prio 1 handle {mark} fw", check=False)
    run(f"tc filter add dev {IFACE} parent {ROOT_HANDLE} protocol ip prio 1 handle {mark} fw flowid {classid}")

    run(f"iptables -t mangle -D QOD_MARK -s {ip} -j MARK --set-mark {mark}", check=False)
    run(f"iptables -t mangle -D QOD_MARK -s {ip} -j RETURN", check=False)
    run(f"iptables -t mangle -A QOD_MARK -s {ip} -j MARK --set-mark {mark}")
    run(f"iptables -t mangle -A QOD_MARK -s {ip} -j RETURN")  # MARK is non-terminal -- required


def revert(ip):
    mark = _mark_for(ip)
    run(f"iptables -t mangle -D QOD_MARK -s {ip} -j MARK --set-mark {mark}", check=False)
    run(f"iptables -t mangle -D QOD_MARK -s {ip} -j RETURN", check=False)
    run(f"tc filter del dev {IFACE} parent {ROOT_HANDLE} protocol ip prio 1 handle {mark} fw", check=False)
    # class left in place at floor rate so a fast re-admit doesn't hit
    # HTB's cold-class ramp-up; only the classification is removed, so
    # unmarked traffic now falls through to DEFAULT_CLASS automatically.


class EnforcerHandler(JsonHandler):
    def do_POST(self):
        body = self._read_json()
        if self.path == "/enforce":
            enforce(body["ip"], body.get("rate_mbps", 0.0), body.get("ceil_mbps", 0.0))
            self._send_json(200, {"ip": body["ip"], "classid": IP_TO_CLASSID[body["ip"]]})
        elif self.path == "/revert":
            revert(body["ip"])
            self._send_json(200, {"ip": body["ip"]})
        else:
            self._send_json(404, {"error": "no such resource"})


if __name__ == "__main__":
    setup_bottleneck()
    serve(EnforcerHandler, CP_HOST_IP, UPF_ENFORCER_PORT, "UPF-enforcer")
    import time
    while True:
        time.sleep(3600)
