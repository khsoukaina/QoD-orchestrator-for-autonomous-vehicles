"""
drone_app.py -- one instance per inspection drone (DRONE_ID env var).

Deliberately makes zero calls into NEF/PCF/AF. It exists to occupy the
default best-effort HTB class as background contention, so the fairness/
starvation KPIs (see run_experiment.py) have something real to measure.
"""
import os
import socket
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import UE_REGISTRY

DRONE_ID = os.environ["DRONE_ID"]
PORT = int(os.environ.get("PORT", "9021"))
UESIMTUN_IP = os.environ.get("UESIMTUN_IP") or UE_REGISTRY.get(DRONE_ID, {}).get("uesimtun_ip")
SINK_HOST = os.environ["SINK_HOST"]  # no default on purpose -- 10.60.0.x is now real UE address space
SINK_PORT = int(os.environ.get("SINK_PORT", "6000"))
TARGET_MBPS = float(os.environ.get("TARGET_MBPS", "6.0"))

if __name__ == "__main__":
    print(f"[{DRONE_ID}] starting: port={PORT} target={TARGET_MBPS}Mbps (best-effort, no QoD)")
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    if UESIMTUN_IP:
        sock.bind((UESIMTUN_IP, 0))
        print(f"[{DRONE_ID}] traffic bound to {UESIMTUN_IP} (uesimtunX)")
    else:
        print(f"[{DRONE_ID}] WARNING: no uesimtun_ip known -- using default route, not the PDU session")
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
