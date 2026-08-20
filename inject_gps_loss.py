#!/usr/bin/env python3
"""
inject_gps_loss.py -- interactive fault injection for a live run.

Unlike the previous version, this does NOT touch tc/HTB itself. It only
flips the target shuttle's local anomaly flag over HTTP; everything
downstream (NWDAF scoring, NEF/AF/PCF, enforcement) reacts through the real
exposure chain, which is the point of this rewrite.

Usage:
  python3 inject_gps_loss.py shuttle-3 on
  python3 inject_gps_loss.py shuttle-3 off
"""
import sys
import urllib.request

SHUTTLE_CONTROL_PORTS = {
    "shuttle-1": 9101, "shuttle-2": 9102, "shuttle-3": 9103,
    "shuttle-4": 9104, "shuttle-5": 9105,
}


def main():
    if len(sys.argv) != 3 or sys.argv[2] not in ("on", "off"):
        print(f"usage: {sys.argv[0]} <shuttle-id> <on|off>")
        sys.exit(1)

    shuttle_id, action = sys.argv[1], sys.argv[2]
    port = SHUTTLE_CONTROL_PORTS.get(shuttle_id)
    if port is None:
        print(f"unknown shuttle id '{shuttle_id}', expected one of {list(SHUTTLE_CONTROL_PORTS)}")
        sys.exit(1)

    path = "/inject" if action == "on" else "/recover"
    url = f"http://127.0.0.1:{port}{path}"
    req = urllib.request.Request(url, data=b"{}", method="POST",
                                  headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=2) as resp:
        print(f"{shuttle_id}: {resp.read().decode()}")


if __name__ == "__main__":
    main()
