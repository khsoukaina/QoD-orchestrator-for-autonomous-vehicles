"""
af_shuttle_emergency.py -- Application Function for the shuttle-LIDAR
emergency use case. Handles all 5 shuttles (single multi-tenant AF rather
than one process per shuttle).

TRIGGER_MODE (env var, default "predictive"):
  reactive   -- requests QoD only once shuttle_app reports a confirmed
                GPS-loss event (baseline D1 condition)
  predictive -- subscribes to NEF's Analytics Exposure for QOS_SUSTAINABILITY
                per shuttle and requests QoD on the NWDAF emulator's
                threshold-crossing, ahead of the hard-loss event (D2 -- the
                actual contribution)

This is where the "very innovative" piece from the design discussion lives:
the AF does NOT arbitrate between shuttles itself. It only derives an ARP
(priorityLevel / preemptCap / preemptVuln) from the analytics signal and
hands it to NEF -> PCF, which does the actual admission/pre-emption (see
pcf_service.py). The severity->priorityLevel mapping below is a first-pass
placeholder, deliberately simple -- refine it once you have real
reconstruction-error distributions to calibrate against.
"""
import csv
import os
import time
import threading
import urllib.request
import json as json_lib

from common import JsonHandler, serve, CP_NS_IP, AF_SHUTTLE_PORT, AF_SHUTTLE_BASE, NEF_BASE, UE_REGISTRY, now_str

EVENTS_CSV = "af_events.csv"
_csv_lock = threading.Lock()


def _log_event(gpsi, event, arp, granted_mbps, status):
    is_new = not os.path.exists(EVENTS_CSV)
    with _csv_lock, open(EVENTS_CSV, "a", newline="") as f:
        w = csv.writer(f)
        if is_new:
            w.writerow(["timestamp", "gpsi", "event", "priority_level", "preempt_cap",
                        "preempt_vuln", "granted_mbps", "status"])
        w.writerow([time.time(), gpsi, event,
                    (arp or {}).get("priorityLevel"), (arp or {}).get("preemptCap"),
                    (arp or {}).get("preemptVuln"), granted_mbps, status])

TRIGGER_MODE = os.environ.get("TRIGGER_MODE", "predictive")
HIGH_SEVERITY_SCORE = float(os.environ.get("HIGH_SEVERITY_SCORE", "0.05"))

# gpsi -> NEF AsSessionWithQoS subscriptionId currently open for this shuttle
ACTIVE_SESSIONS = {}


def _post(url, payload):
    data = json_lib.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, method="POST",
                                  headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=2) as resp:
        return json_lib.loads(resp.read())


def _delete(url):
    req = urllib.request.Request(url, method="DELETE")
    urllib.request.urlopen(req, timeout=2)


def _arp_for_severity(score):
    """Placeholder severity -> ARP mapping. priorityLevel 1 = highest."""
    priority_level = 1 if score >= HIGH_SEVERITY_SCORE else 2
    return {
        "priorityLevel": priority_level,
        "preemptCap": "MAY_PREEMPT",
        "preemptVuln": "PREEMPTABLE",  # a worse concurrent emergency can still bump this one
    }


def _request_qos(gpsi, score):
    if gpsi in ACTIVE_SESSIONS:
        return  # already have an open session for this shuttle
    arp = _arp_for_severity(score)
    resp = _post(f"{NEF_BASE}/3gpp-as-session-with-qos/v1/af-shuttle-emergency/subscriptions", {
        "ueId": {"gpsi": gpsi},
        "qosReference": "LIDAR_EMERGENCY",
        "arp": arp,
        "notificationUri": f"{AF_SHUTTLE_BASE}/qos-status",
    })
    ACTIVE_SESSIONS[gpsi] = resp.get("subscriptionId")
    print(f"[{now_str()}] [af-shuttle] {gpsi}: requested LIDAR_EMERGENCY QoD, "
          f"arp={arp}, status={resp.get('qosStatus')}, granted={resp.get('grantedMbps')}Mbps")
    _log_event(gpsi, "REQUEST", arp, resp.get("grantedMbps"), resp.get("qosStatus"))


def _release_qos(gpsi):
    sub_id = ACTIVE_SESSIONS.pop(gpsi, None)
    if not sub_id:
        return
    try:
        _delete(f"{NEF_BASE}/3gpp-as-session-with-qos/v1/af-shuttle-emergency/subscriptions/{sub_id}")
        print(f"[{now_str()}] [af-shuttle] {gpsi}: released LIDAR_EMERGENCY QoD")
        _log_event(gpsi, "RELEASE", None, None, "RELEASED")
    except Exception as exc:
        print(f"[af-shuttle] warning: release failed for {gpsi}: {exc}")


def _subscribe_analytics(gpsi):
    for attempt in range(10):
        try:
            _post(f"{NEF_BASE}/nnef-analyticsexposure/v1/subscriptions", {
                "analyticsId": "QOS_SUSTAINABILITY",
                "target": {"gpsi": gpsi},
                "notificationUri": f"{AF_SHUTTLE_BASE}/notify",
            })
            print(f"[af-shuttle] {gpsi}: subscribed to QOS_SUSTAINABILITY analytics")
            return
        except Exception:
            time.sleep(1)
    print(f"[af-shuttle] {gpsi}: FAILED to subscribe to analytics after 10 attempts")


def _init_predictive():
    for gpsi, info in UE_REGISTRY.items():
        if info["kind"] == "shuttle":
            _subscribe_analytics(gpsi)


class AfShuttleHandler(JsonHandler):
    def do_POST(self):
        if self.path == "/notify":
            self._handle_analytics_notify()
        elif self.path == "/event/gps-loss":
            self._handle_reactive_event()
        elif self.path == "/qos-status":
            body = self._read_json()
            print(f"[af-shuttle] qos-status update: {body}")
            self._send_json(200, {})
        else:
            self._send_json(404, {"error": "no such resource"})

    def _handle_analytics_notify(self):
        body = self._read_json()
        if TRIGGER_MODE != "predictive":
            self._send_json(200, {"ignored": "not in predictive mode"})
            return
        gpsi, score, crossed = body["gpsi"], body.get("score", 0.0), body.get("thresholdCrossed")
        if crossed:
            _request_qos(gpsi, score)
        else:
            _release_qos(gpsi)
        self._send_json(200, {})

    def _handle_reactive_event(self):
        body = self._read_json()
        if TRIGGER_MODE != "reactive":
            self._send_json(200, {"ignored": "not in reactive mode"})
            return
        gpsi, hard_loss = body["gpsi"], body.get("hardLoss", False)
        if hard_loss:
            _request_qos(gpsi, score=1.0)  # reactive mode has no severity signal
        else:
            _release_qos(gpsi)
        self._send_json(200, {})


if __name__ == "__main__":
    serve(AfShuttleHandler, CP_NS_IP, AF_SHUTTLE_PORT, "AF-shuttle-emergency")
    print(f"[af-shuttle] trigger mode = {TRIGGER_MODE}")
    if TRIGGER_MODE == "predictive":
        threading.Thread(target=_init_predictive, daemon=True).start()
    while True:
        time.sleep(3600)
