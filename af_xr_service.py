"""
af_xr_service.py -- Application Function for onboard passenger XR sessions.

Deliberately simple: XR requests a fixed, low-priority, preemptable QoD
session once (at boarding) and holds it for the ride. It never preempts
anyone else and is always the first thing sacrificed when a shuttle's own
LIDAR_EMERGENCY session needs headroom -- that's the point of giving it
priorityLevel 8 / preemptVuln PREEMPTABLE.

  POST /session/start  {"gpsi": str}
  POST /session/stop   {"gpsi": str}
"""
import urllib.request
import json as json_lib

from common import JsonHandler, serve, CP_NS_IP, AF_XR_PORT, AF_XR_BASE, NEF_BASE

XR_ARP = {
    "priorityLevel": 8,
    "preemptCap": "NOT_PREEMPT",
    "preemptVuln": "PREEMPTABLE",
}

ACTIVE_SESSIONS = {}  # gpsi -> NEF subscriptionId


def _post(url, payload):
    data = json_lib.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, method="POST",
                                  headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=2) as resp:
        return json_lib.loads(resp.read())


def _delete(url):
    req = urllib.request.Request(url, method="DELETE")
    urllib.request.urlopen(req, timeout=2)


class AfXrHandler(JsonHandler):
    def do_POST(self):
        if self.path == "/session/start":
            self._start_session()
        elif self.path == "/session/stop":
            self._stop_session()
        elif self.path == "/qos-status":
            print(f"[af-xr] qos-status update: {self._read_json()}")
            self._send_json(200, {})
        else:
            self._send_json(404, {"error": "no such resource"})

    def _start_session(self):
        gpsi = self._read_json()["gpsi"]
        if gpsi in ACTIVE_SESSIONS:
            self._send_json(200, {"already": "active"})
            return
        resp = _post(f"{NEF_BASE}/3gpp-as-session-with-qos/v1/af-xr/subscriptions", {
            "ueId": {"gpsi": gpsi},
            "qosReference": "XR_STANDARD",
            "arp": XR_ARP,
            "notificationUri": f"{AF_XR_BASE}/qos-status",
        })
        ACTIVE_SESSIONS[gpsi] = resp.get("subscriptionId")
        print(f"[af-xr] {gpsi}: XR_STANDARD session started, granted={resp.get('grantedMbps')}Mbps")
        self._send_json(200, resp)

    def _stop_session(self):
        gpsi = self._read_json()["gpsi"]
        sub_id = ACTIVE_SESSIONS.pop(gpsi, None)
        if sub_id:
            _delete(f"{NEF_BASE}/3gpp-as-session-with-qos/v1/af-xr/subscriptions/{sub_id}")
            print(f"[af-xr] {gpsi}: XR_STANDARD session stopped")
        self._send_json(200, {})


if __name__ == "__main__":
    serve(AfXrHandler, CP_NS_IP, AF_XR_PORT, "AF-xr")
    import time
    while True:
        time.sleep(3600)
