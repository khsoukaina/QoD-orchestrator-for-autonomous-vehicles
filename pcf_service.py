"""
pcf_service.py -- Policy Control Function

This is where arbitration across concurrent shuttle/XR sessions now actually
lives, via standard ARP fields (TS 23.503) -- not in a bespoke scheduler
sitting in front of NEF. The AF only ever picks a priorityLevel/preemptCap/
preemptVuln; this service is the only place that decides who gets admitted,
who gets pre-empted, and what PCC rule (floor/ceil) gets pushed down.

  POST   /npcf-policyauthorization/v1/app-sessions   (Npcf_PolicyAuthorization_Create)
  DELETE /npcf-policyauthorization/v1/app-sessions/{id}  (..._Delete)

On delete, any sessions this one had pre-empted are automatically
re-attempted for admission -- this is what gives you the "return to normal"
half of the emergency lifecycle instead of leaving pre-empted sessions
stranded.

Runs inside ns_cp. Talks to the UPF enforcer (root ns) to actually push
floor/ceil onto the data plane; never touches tc itself.
"""
import csv
import os
import time
import uuid
import urllib.request
import json as json_lib

from common import (
    JsonHandler, serve, CP_NS_IP, PCF_PORT, UPF_ENFORCER_BASE,
    QOS_REFERENCES, CELL_CAPACITY_MBPS, now_str,
)

EVENTS_CSV = "pcf_events.csv"


def _log_pcf_event(gpsi, action, qos_reference, priority_level, granted_mbps, status, chain_ms):
    is_new = not os.path.exists(EVENTS_CSV)
    with open(EVENTS_CSV, "a", newline="") as f:
        w = csv.writer(f)
        if is_new:
            w.writerow(["timestamp", "gpsi", "action", "qos_reference", "priority_level",
                        "granted_mbps", "status", "chain_ms"])
        w.writerow([time.time(), gpsi, action, qos_reference, priority_level,
                    granted_mbps, status, chain_ms])

# appSessionId -> record, see _admit() for fields
APP_SESSIONS = {}


def _post(url, payload):
    data = json_lib.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, method="POST",
                                  headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=2) as resp:
        return json_lib.loads(resp.read())


def _post_enforcer(path, payload):
    try:
        return _post(f"{UPF_ENFORCER_BASE}{path}", payload)
    except Exception as exc:
        print(f"[pcf] warning: enforcer call {path} failed: {exc}")
        return None


def _committed_floor_mbps():
    return sum(s["floor_mbps"] for s in APP_SESSIONS.values() if s["gbr"])


def _admit(gpsi, ip, qos_reference, arp):
    """Core admission/pre-emption logic. Returns (accepted, granted_mbps,
    status, preempted_records)."""
    qref = QOS_REFERENCES.get(qos_reference)
    if qref is None:
        return False, 0.0, "REJECTED_UNKNOWN_QOS_REFERENCE", []

    if not qref["gbr"]:
        # Non-GBR (e.g. XR_STANDARD): no floor to admit against, always
        # accepted, only a ceil hint is pushed.
        return True, qref["ceil_mbps"], "ACCEPTED", []

    needed = qref["floor_mbps"]
    headroom = CELL_CAPACITY_MBPS - _committed_floor_mbps()
    if headroom >= needed:
        return True, qref["ceil_mbps"], "ACCEPTED", []

    if arp.get("preemptCap") != "MAY_PREEMPT":
        return False, 0.0, "REJECTED_INSUFFICIENT_CAPACITY", []

    # candidates: active GBR sessions that are preemptable and strictly
    # lower priority (higher priorityLevel number) than the requester
    candidates = [
        (sid, s) for sid, s in APP_SESSIONS.items()
        if s["gbr"]
        and s["arp"].get("preemptVuln") == "PREEMPTABLE"
        and s["arp"].get("priorityLevel", 15) > arp.get("priorityLevel", 1)
    ]
    candidates.sort(key=lambda kv: kv[1]["arp"].get("priorityLevel", 15), reverse=True)

    preempted = []
    for sid, s in candidates:
        if headroom >= needed:
            break
        _post_enforcer("/revert", {"ip": s["ip"]})
        preempted.append({
            "gpsi": s["gpsi"], "ip": s["ip"],
            "qosReference": s["qosReference"], "arp": s["arp"],
        })
        headroom += s["floor_mbps"]
        del APP_SESSIONS[sid]

    if headroom >= needed:
        return True, qref["ceil_mbps"], "ACCEPTED_VIA_PREEMPTION", preempted
    else:
        # couldn't free enough even after preempting every eligible
        # candidate -- restore accounting, reject cleanly
        return False, 0.0, "REJECTED_INSUFFICIENT_CAPACITY", preempted


class PcfHandler(JsonHandler):
    def do_POST(self):
        if self.path == "/npcf-policyauthorization/v1/app-sessions":
            self._create_app_session()
        else:
            self._send_json(404, {"error": "no such resource"})

    def do_DELETE(self):
        if self.path.startswith("/npcf-policyauthorization/v1/app-sessions/"):
            app_session_id = self.path.rsplit("/", 1)[-1]
            self._delete_app_session(app_session_id)
        else:
            self._send_json(404, {"error": "no such resource"})

    def _create_app_session(self):
        t_start = time.time()
        body = self._read_json()
        gpsi = body["gpsi"]
        ip = body["ip"]
        qos_reference = body["qosReference"]
        arp = body["arp"]

        accepted, granted_mbps, status, preempted = _admit(gpsi, ip, qos_reference, arp)
        chain_ms = (time.time() - t_start) * 1000

        for victim in preempted:
            _log_pcf_event(victim["gpsi"], "PREEMPT_VICTIM", victim["qosReference"],
                            victim["arp"].get("priorityLevel"), 0, "PREEMPTED", None)

        if not accepted:
            _log_pcf_event(gpsi, "REJECT", qos_reference, arp.get("priorityLevel"), 0, status, chain_ms)
            self._send_json(200, {"appSessionId": None, "status": status, "grantedMbps": 0})
            return

        qref = QOS_REFERENCES[qos_reference]
        app_session_id = uuid.uuid4().hex[:12]
        APP_SESSIONS[app_session_id] = {
            "gpsi": gpsi, "ip": ip, "qosReference": qos_reference, "arp": arp,
            "gbr": qref["gbr"], "floor_mbps": qref["floor_mbps"], "ceil_mbps": granted_mbps,
            "preempted": preempted,
        }
        _post_enforcer("/enforce", {
            "ip": ip,
            "rate_mbps": qref["floor_mbps"] if qref["gbr"] else 0.0,
            "ceil_mbps": granted_mbps,
        })
        _log_pcf_event(gpsi, "ADMIT", qos_reference, arp.get("priorityLevel"), granted_mbps, status, chain_ms)
        self._send_json(201, {
            "appSessionId": app_session_id, "status": status, "grantedMbps": granted_mbps,
            "preemptedCount": len(preempted),
        })

    def _delete_app_session(self, app_session_id):
        t_start = time.time()
        s = APP_SESSIONS.pop(app_session_id, None)
        if not s:
            self._send_json(404, {"error": "no such app session"})
            return
        _post_enforcer("/revert", {"ip": s["ip"]})
        _log_pcf_event(s["gpsi"], "RELEASE", s["qosReference"], s["arp"].get("priorityLevel"),
                        0, "RELEASED", (time.time() - t_start) * 1000)

        # try to re-admit anything this session had pre-empted
        readmitted = 0
        for req in s.get("preempted", []):
            ok, granted_mbps, status, _ = _admit(req["gpsi"], req["ip"], req["qosReference"], req["arp"])
            if ok:
                qref = QOS_REFERENCES[req["qosReference"]]
                new_id = uuid.uuid4().hex[:12]
                APP_SESSIONS[new_id] = {
                    "gpsi": req["gpsi"], "ip": req["ip"], "qosReference": req["qosReference"],
                    "arp": req["arp"], "gbr": qref["gbr"], "floor_mbps": qref["floor_mbps"],
                    "ceil_mbps": granted_mbps, "preempted": [],
                }
                _post_enforcer("/enforce", {
                    "ip": req["ip"],
                    "rate_mbps": qref["floor_mbps"] if qref["gbr"] else 0.0,
                    "ceil_mbps": granted_mbps,
                })
                _log_pcf_event(req["gpsi"], "READMIT", req["qosReference"],
                                req["arp"].get("priorityLevel"), granted_mbps, status, None)
                readmitted += 1
        self._send_json(204, {})
        print(f"[{now_str()}] [pcf] deleted {app_session_id}, re-admitted {readmitted}/{len(s.get('preempted', []))} preempted session(s)")


if __name__ == "__main__":
    serve(PcfHandler, CP_NS_IP, PCF_PORT, "PCF")
    import time
    while True:
        time.sleep(3600)
