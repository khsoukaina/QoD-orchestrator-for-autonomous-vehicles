"""
shuttle_app.py -- one instance per shuttle (SHUTTLE_ID env var, e.g. shuttle-1).

Kept deliberately thin: this rewrite is about the NEF/PCF/AF exposure chain,
not RAN traffic shaping, so the data-plane side here is a stand-in you can
swap out. It does three things:

  1. Sends UDP traffic to a sink at a rate that ramps from nominal to
     emergency once GPS loss is injected locally (real bytes on the wire, so
     the UPF enforcer's HTB classes have something to actually shape).
  2. Feeds telemetry samples to the NWDAF emulator's /ingest endpoint --
     precision_gps_proxy degrades on injection, lidar_mbps tracks the real
     send rate. This is what the LSTM autoencoder scores.
  3. In reactive mode, also posts the hard-loss event directly to the AF so
     the D1 baseline has a trigger to compare against.

  For real measured LIDAR throughput instead of the synthetic ramp, swap
  step 1 for parsing your existing iperf3 --json-stream output -- the
  ingest() call in step 2 is the only thing that needs the number.
"""
import os
import random
import csv
import socket
import threading
import time
import urllib.request
import json as json_lib

import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import JsonHandler, serve, UE_REGISTRY

GROUND_TRUTH_CSV = "injection_log.csv"


def _log_ground_truth(gpsi, action):
    is_new = not os.path.exists(GROUND_TRUTH_CSV)
    with open(GROUND_TRUTH_CSV, "a", newline="") as f:
        w = csv.writer(f)
        if is_new:
            w.writerow(["timestamp", "gpsi", "action"])
        w.writerow([time.time(), gpsi, action])

SHUTTLE_ID = os.environ["SHUTTLE_ID"]  # e.g. "shuttle-1"
PORT = int(os.environ.get("PORT", "9001"))
CONTROL_PORT = PORT + 100  # e.g. shuttle-1 on 9001 -> control on 9101

# Source address to bind the traffic socket to, so it egresses through this
# shuttle's PDU session (uesimtunX) instead of the host's default route.
# Falls back to the registry's placeholder if not overridden -- see the
# warning in common.py about confirming the real assigned IP.
UESIMTUN_IP = os.environ.get("UESIMTUN_IP") or UE_REGISTRY.get(SHUTTLE_ID, {}).get("uesimtun_ip")
SINK_HOST = os.environ["SINK_HOST"]  # no default on purpose -- 10.60.0.x is now real UE address space
SINK_PORT = int(os.environ.get("SINK_PORT", "6000"))
NWDAF_INGEST_URL = os.environ.get("NWDAF_INGEST_URL", "http://192.168.50.2:8095/ingest")
AF_SHUTTLE_EVENT_URL = os.environ.get("AF_SHUTTLE_EVENT_URL", "http://192.168.50.2:8091/event/gps-loss")
TRIGGER_MODE = os.environ.get("TRIGGER_MODE", "predictive")
REACTIVE_CONFIRM_DELAY_S = float(os.environ.get("REACTIVE_CONFIRM_DELAY_S", "5.0"))

NOMINAL_MBPS = 2.0
EMERGENCY_MBPS = 25.0
RAMP_SECONDS = 3.0

FORCED_GPS_LOSS_T = float(os.environ.get("FORCED_GPS_LOSS_T", "-1"))   # seconds after start, -1 = never
RECOVERY_AFTER_S = float(os.environ.get("RECOVERY_AFTER_S", "20"))     # duration of the injected anomaly

state = {"anomalous": False, "start": time.time()}


def _post(url, payload):
    data = json_lib.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, method="POST",
                                  headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=2)


def _current_target_mbps():
    if not state["anomalous"]:
        return NOMINAL_MBPS
    elapsed_since_onset = time.time() - state["onset"]
    ramp = min(elapsed_since_onset / RAMP_SECONDS, 1.0)
    return NOMINAL_MBPS + ramp * (EMERGENCY_MBPS - NOMINAL_MBPS)


def traffic_loop():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    if UESIMTUN_IP:
        sock.bind((UESIMTUN_IP, 0))
        print(f"[{SHUTTLE_ID}] traffic bound to {UESIMTUN_IP} (uesimtunX)")
    else:
        print(f"[{SHUTTLE_ID}] WARNING: no uesimtun_ip known -- traffic will use the "
              f"default route, NOT the PDU session. Fine for exposure-chain smoke "
              f"testing, meaningless for real HTB/throughput numbers.")
    payload = b"\x00" * 1200  # ~MTU-sized UDP payload
    BURST = 50
    while True:
        target_mbps = _current_target_mbps()
        pps = max(1.0, (target_mbps * 1_000_000 / 8) / len(payload))
        burst_interval = BURST / pps
        t0 = time.monotonic()
        for _ in range(BURST):
            try:
                sock.sendto(payload, (SINK_HOST, SINK_PORT))
            except OSError:
                pass
        remaining = burst_interval - (time.monotonic() - t0)
        if remaining > 0:
            time.sleep(remaining)


def telemetry_loop():
    while True:
        precision_gps_proxy = 0.9 + (0.6 if state["anomalous"] else 0.0) + random.gauss(0, 0.02)  # higher = worse, plus sensor noise
        lidar_mbps = _current_target_mbps() + random.gauss(0, 0.05)
        try:
            _post(NWDAF_INGEST_URL, {
                "gpsi": SHUTTLE_ID,
                "precisionGpsProxy": precision_gps_proxy,
                "lidarMbps": lidar_mbps,
            })
        except Exception as exc:
            print(f"[{SHUTTLE_ID}] warning: telemetry ingest failed: {exc}")
        time.sleep(0.2)  # 5 Hz


def trigger_anomaly():
    state["anomalous"] = True
    state["onset"] = time.time()
    print(f"[{SHUTTLE_ID}] GPS loss ON (true onset) at t={time.time() - state['start']:.1f}s")
    _log_ground_truth(SHUTTLE_ID, "ON")
    if TRIGGER_MODE == "reactive":
        def _delayed_confirm():
            time.sleep(REACTIVE_CONFIRM_DELAY_S)
            if not state["anomalous"]:
                return
            try:
                _post(AF_SHUTTLE_EVENT_URL, {"gpsi": SHUTTLE_ID, "hardLoss": True})
                print(f"[{SHUTTLE_ID}] GPS loss CONFIRMED (reactive) {REACTIVE_CONFIRM_DELAY_S}s after true onset")
            except Exception as exc:
                print(f"[{SHUTTLE_ID}] warning: reactive event post failed: {exc}")
        threading.Thread(target=_delayed_confirm, daemon=True).start()


def clear_anomaly():
    state["anomalous"] = False
    print(f"[{SHUTTLE_ID}] GPS loss OFF (true recovery) at t={time.time() - state['start']:.1f}s")
    _log_ground_truth(SHUTTLE_ID, "OFF")
    if TRIGGER_MODE == "reactive":
        def _delayed_recovery_confirm():
            time.sleep(REACTIVE_CONFIRM_DELAY_S)
            if state["anomalous"]:
                return
            try:
                _post(AF_SHUTTLE_EVENT_URL, {"gpsi": SHUTTLE_ID, "hardLoss": False})
                print(f"[{SHUTTLE_ID}] GPS recovery CONFIRMED (reactive) {REACTIVE_CONFIRM_DELAY_S}s after true recovery")
            except Exception as exc:
                print(f"[{SHUTTLE_ID}] warning: reactive recovery post failed: {exc}")
        threading.Thread(target=_delayed_recovery_confirm, daemon=True).start()


def anomaly_injection_loop():
    """Scripted injection for reproducible D0-D3 runs. For interactive/manual
    injection during a live run, use inject_gps_loss.py against the control
    port instead (POST /inject and /recover below)."""
    if FORCED_GPS_LOSS_T < 0:
        return
    while time.time() - state["start"] < FORCED_GPS_LOSS_T:
        time.sleep(0.1)
    trigger_anomaly()
    time.sleep(RECOVERY_AFTER_S)
    clear_anomaly()


class ControlHandler(JsonHandler):
    def do_POST(self):
        if self.path == "/inject":
            trigger_anomaly()
        elif self.path == "/recover":
            clear_anomaly()
        else:
            self._send_json(404, {"error": "no such resource"})
            return
        self._send_json(200, {"anomalous": state["anomalous"]})


if __name__ == "__main__":
    print(f"[{SHUTTLE_ID}] starting: port={PORT} control_port={CONTROL_PORT} "
          f"sink={SINK_HOST}:{SINK_PORT} forced_loss_t={FORCED_GPS_LOSS_T} trigger_mode={TRIGGER_MODE}")
    serve(ControlHandler, "0.0.0.0", CONTROL_PORT, f"{SHUTTLE_ID}-control")
    threading.Thread(target=traffic_loop, daemon=True).start()
    threading.Thread(target=telemetry_loop, daemon=True).start()
    anomaly_injection_loop()
    while True:
        time.sleep(3600)
