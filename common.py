"""
Shared constants and helpers for the NEF/PCF/AF core-network testbed.

Run every service from this directory (qod_core/), or `export PYTHONPATH=$PWD`
first, so `import common` resolves.
"""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def now_str():
    return time.strftime("%H:%M:%S", time.localtime()) + f".{int((time.time() % 1) * 1000):03d}"

# --- Control-plane addressing -------------------------------------------
# ns_cp is created by setup_control_plane.sh. NEF/PCF/NWDAF-emulator/AFs all
# bind to the ns_cp side (CP_NS_IP) and are isolated from the UPF's traffic.
# The UPF enforcer is the one process that must live in the ROOT namespace
# (upfgtp only exists there), reachable from ns_cp via the host-side veth IP.
CP_NS_IP = "192.168.50.2"
CP_HOST_IP = "192.168.50.1"

NEF_PORT = 8080
PCF_PORT = 8081
NWDAF_PORT = 8095
AF_SHUTTLE_PORT = 8091
AF_XR_PORT = 8092
UPF_ENFORCER_PORT = 8099  # root namespace, bound to CP_HOST_IP

NEF_BASE = f"http://{CP_NS_IP}:{NEF_PORT}"
PCF_BASE = f"http://{CP_NS_IP}:{PCF_PORT}"
NWDAF_BASE = f"http://{CP_NS_IP}:{NWDAF_PORT}"
AF_SHUTTLE_BASE = f"http://{CP_NS_IP}:{AF_SHUTTLE_PORT}"
AF_XR_BASE = f"http://{CP_NS_IP}:{AF_XR_PORT}"
UPF_ENFORCER_BASE = f"http://{CP_HOST_IP}:{UPF_ENFORCER_PORT}"

# --- Slice capacity model (shared bottleneck on upfgtp for the URLLC slice) ---
CELL_CAPACITY_MBPS = 28.0
MIN_FLOOR_MBPS = 5.0

# --- QoS reference catalogue ---------------------------------------------
# LIDAR_EMERGENCY has no clean standardized-5QI match (sustained ~25 Mbps at a
# delay-critical PDB doesn't fit the industrial-automation 82-86 range) --
# modelled deliberately as an operator-defined 5QI negotiated dynamically via
# CAMARA QoD, per TS 23.501 S5.7.1, rather than pre-provisioned.
QOS_REFERENCES = {
    "LIDAR_EMERGENCY": {
        "5qi": "op-def-130",
        "gbr": True,
        "floor_mbps": MIN_FLOOR_MBPS,
        "ceil_mbps": 25.0,
    },
    "XR_STANDARD": {
        "5qi": 80,  # TS 23.501 Table 5.7.4-1 -- Low Latency eMBB / AR-VR
        "gbr": False,
        "floor_mbps": 0.0,
        "ceil_mbps": 15.0,
    },
}

# --- Static UE registry ---------------------------------------------------
# gpsi -> transport-level identity on the testbed. "port" is the UDP dst port
# each traffic-generator app uses -- it is what the UPF enforcer's iptables
# MARK rules classify on. "uesimtun_ip" is the source address the app binds
# its socket to so traffic actually egresses through that UE's PDU session
# instead of the host's default route.
#
# Filled in from `ip -4 -o addr show uesimtunN` on l-22513 (uesimtun0..7,
# all /24 on 10.60.0.0/24). There were 8 confirmed IPs for 9 registered UEs
# (5 shuttles + 2 XR + 2 drones) -- assigned here in registration order
# (uesimtun0->shuttle-1 ... uesimtun7->drone-1). drone-2 has no confirmed
# uesimtunX yet: uesimtun_ip is None so drone_app.py fails loudly instead of
# silently reusing another UE's address. Confirm the assignment order is
# actually right (check UERANSIM's per-UE config / registration logs) and
# fill in drone-2 before trusting drone traffic.
UE_REGISTRY = {
    "shuttle-1": {"port": 9001, "kind": "shuttle", "uesimtun_ip": "10.60.0.1"},
    "shuttle-2": {"port": 9002, "kind": "shuttle", "uesimtun_ip": "10.60.0.2"},
    "shuttle-3": {"port": 9003, "kind": "shuttle", "uesimtun_ip": "10.60.0.3"},
    "shuttle-4": {"port": 9004, "kind": "shuttle", "uesimtun_ip": "10.60.0.4"},
    "shuttle-5": {"port": 9005, "kind": "shuttle", "uesimtun_ip": "10.60.0.5"},
    "xr-1": {"port": 9011, "kind": "xr", "shuttle": "shuttle-1", "uesimtun_ip": "10.60.0.6"},
    "xr-2": {"port": 9012, "kind": "xr", "shuttle": "shuttle-2", "uesimtun_ip": "10.60.0.7"},
    "drone-1": {"port": 9021, "kind": "drone", "uesimtun_ip": "10.60.0.8"},
    "drone-2": {"port": 9022, "kind": "drone", "uesimtun_ip": None},  # UNCONFIRMED -- 9th UE, no IP given yet
}


class JsonHandler(BaseHTTPRequestHandler):
    """Minimal JSON-in/JSON-out base handler. Subclasses override do_GET/
    do_POST/do_DELETE and use self._read_json() / self._send_json()."""

    def _read_json(self):
        length = int(self.headers.get("Content-Length", 0))
        if length == 0:
            return {}
        return json.loads(self.rfile.read(length))

    def _send_json(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        name = getattr(self.server, "service_name", "svc")
        print(f"[{now_str()}] [{name}] {self.address_string()} - {fmt % args}")


def serve(handler_cls, host, port, service_name):
    server = ThreadingHTTPServer((host, port), handler_cls)
    server.service_name = service_name
    print(f"[{service_name}] listening on {host}:{port}")
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server
