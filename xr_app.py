"""
xr_app.py -- one instance per passenger XR device (XR_ID env var, e.g. xr-1).

Requests a QoD session once at startup (fixed, low-priority, preemptable --
see af_xr_service.py) and then just generates steady DL-pattern traffic.
Unlike the shuttle, it never re-triggers anything itself.
"""
import os
import socket
import sys
import time
import urllib.request
import json as json_lib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import UE_REGISTRY

XR_ID = os.environ["XR_ID"]
PORT = int(os.environ.get("PORT", "9011"))
SINK_HOST = os.environ["SINK_HOST"]  # no default on purpose -- 10.60.0.x is now real UE address space
SINK_PORT = int(os.environ.get("SINK_PORT", "6000"))
AF_XR_URL = os.environ.get("AF_XR_URL", "http://192.168.50.2:8092")
TARGET_MBPS = float(os.environ.get("TARGET_MBPS", "12.0"))
UESIMTUN_IP = os.environ.get("UESIMTUN_IP") or UE_REGISTRY.get(XR_ID, {}).get("uesimtun_ip")


def _post(url, payload):
    data = json_lib.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, method="POST",
                                  headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=2)


def start_session():
    for attempt in range(10):
        try:
            _post(f"{AF_XR_URL}/session/start", {"gpsi": XR_ID})
            print(f"[{XR_ID}] session started")
            return
        except Exception:
            time.sleep(1)
    print(f"[{XR_ID}] WARNING: could not start session after 10 attempts")


def traffic_loop():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    if UESIMTUN_IP:
        sock.bind((UESIMTUN_IP, 0))
        print(f"[{XR_ID}] traffic bound to {UESIMTUN_IP} (uesimtunX)")
    else:
        print(f"[{XR_ID}] WARNING: no uesimtun_ip known -- using default route, not the PDU session")
    payload = b"\x00" * 1200
    BURST = 50
    pps = max(1.0, (TARGET_MBPS * 1_000_000 / 8) / len(payload))
    burst_interval = BURST / pps
    while True:
        t0 = time.monotonic()
        for _ in range(BURST):
            try:
                sock.sendto(payload, (SINK_HOST, SINK_PORT))
            except OSError:
                pass
        remaining = burst_interval - (time.monotonic() - t0)
        if remaining > 0:
            time.sleep(remaining)


if __name__ == "__main__":
    print(f"[{XR_ID}] starting: port={PORT} target={TARGET_MBPS}Mbps")
    start_session()
    traffic_loop()
