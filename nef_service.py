"""
nef_service.py -- Network Exposure Function

Exposes two northbound APIs to AFs, both modelled on real 3GPP/CAMARA
service operations rather than a bespoke protocol:

  1. AsSessionWithQoS (TS 29.122 / CAMARA QoD-aligned)
       POST   /3gpp-as-session-with-qos/v1/{scsAsId}/subscriptions
       DELETE /3gpp-as-session-with-qos/v1/{scsAsId}/subscriptions/{subId}
     -> translated 1:1 into Npcf_PolicyAuthorization_Create/Delete toward PCF.

  2. Analytics Exposure (Nnef_AnalyticsExposure, TS 23.288 / TS 29.517)
       POST   /nnef-analyticsexposure/v1/subscriptions
     -> registers interest in an analytics ID (here: QOS_SUSTAINABILITY) for
       a target UE with the NWDAF emulator, and relays its push
       notifications back to the AF's notificationUri. NEF is a pass-through
       here on purpose: analytics computation lives in the NWDAF emulator,
       not in NEF, matching the real split of responsibility.

Runs inside ns_cp. NEF never touches tc/HTB directly -- that's PCF's decision
and the enforcer's job.
"""
import uuid
import urllib.request
import json as json_lib

from common import (
    JsonHandler, serve, CP_NS_IP, NEF_PORT, PCF_BASE, UE_REGISTRY,
)

# subId -> {"gpsi":..., "qosReference":..., "notificationUri":..., "pcfAppSessionId":...}
QOS_SUBSCRIPTIONS = {}

# analyticsSubId -> {"gpsi":..., "analyticsId":..., "notificationUri":...}
ANALYTICS_SUBSCRIPTIONS = {}


def _post(url, payload):
    data = json_lib.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, method="POST",
                                  headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=2) as resp:
        return resp.status, json_lib.loads(resp.read())


def _delete(url):
    req = urllib.request.Request(url, method="DELETE")
    with urllib.request.urlopen(req, timeout=2) as resp:
        return resp.status


class NefHandler(JsonHandler):
    def do_POST(self):
        if self.path.startswith("/3gpp-as-session-with-qos/v1/") and self.path.endswith("/subscriptions"):
            self._create_qos_session()
        elif self.path == "/nnef-analyticsexposure/v1/subscriptions":
            self._create_analytics_subscription()
        elif self.path == "/internal/nwdaf-callback":
            self._relay_nwdaf_notification()
        else:
            self._send_json(404, {"error": "no such resource"})

    def do_DELETE(self):
        parts = self.path.rstrip("/").split("/")
        if "subscriptions" in parts and self.path.startswith("/3gpp-as-session-with-qos/v1/"):
            sub_id = parts[-1]
            self._delete_qos_session(sub_id)
        else:
            self._send_json(404, {"error": "no such resource"})

    # -- AsSessionWithQoS ---------------------------------------------
    def _create_qos_session(self):
        body = self._read_json()
        gpsi = body.get("ueId", {}).get("gpsi")
        qos_reference = body.get("qosReference")
        arp = body.get("arp")
        notification_uri = body.get("notificationUri")

        if gpsi not in UE_REGISTRY:
            self._send_json(400, {"error": f"unknown gpsi {gpsi}"})
            return
        if not qos_reference or not arp:
            self._send_json(400, {"error": "qosReference and arp are required"})
            return

        try:
            status, pcf_resp = _post(f"{PCF_BASE}/npcf-policyauthorization/v1/app-sessions", {
                "gpsi": gpsi,
                "ip": UE_REGISTRY[gpsi]["uesimtun_ip"],
                "qosReference": qos_reference,
                "arp": arp,
            })
        except Exception as exc:
            self._send_json(502, {"error": f"PCF unreachable: {exc}"})
            return

        sub_id = uuid.uuid4().hex[:12]
        QOS_SUBSCRIPTIONS[sub_id] = {
            "gpsi": gpsi,
            "qosReference": qos_reference,
            "notificationUri": notification_uri,
            "pcfAppSessionId": pcf_resp.get("appSessionId"),
            "pcfStatus": pcf_resp.get("status"),
        }
        self._send_json(201 if status == 201 else 200, {
            "self": f"/3gpp-as-session-with-qos/v1/af1/subscriptions/{sub_id}",
            "subscriptionId": sub_id,
            "qosStatus": pcf_resp.get("status"),
            "grantedMbps": pcf_resp.get("grantedMbps"),
        })

    def _delete_qos_session(self, sub_id):
        sub = QOS_SUBSCRIPTIONS.pop(sub_id, None)
        if not sub:
            self._send_json(404, {"error": "no such subscription"})
            return
        try:
            _delete(f"{PCF_BASE}/npcf-policyauthorization/v1/app-sessions/{sub['pcfAppSessionId']}")
        except Exception as exc:
            print(f"[nef] warning: PCF delete failed for {sub_id}: {exc}")
        self._send_json(204, {})

    # -- Analytics Exposure ---------------------------------------------
    def _create_analytics_subscription(self):
        body = self._read_json()
        gpsi = body.get("target", {}).get("gpsi")
        analytics_id = body.get("analyticsId", "QOS_SUSTAINABILITY")
        notification_uri = body.get("notificationUri")

        if gpsi not in UE_REGISTRY:
            self._send_json(400, {"error": f"unknown gpsi {gpsi}"})
            return

        sub_id = uuid.uuid4().hex[:12]
        ANALYTICS_SUBSCRIPTIONS[sub_id] = {
            "gpsi": gpsi, "analyticsId": analytics_id, "notificationUri": notification_uri,
        }
        # register the same target with the NWDAF emulator so it knows to
        # start scoring this UE and push updates back to NEF's callback
        try:
            _post("http://%s:8095/register" % CP_NS_IP, {"gpsi": gpsi, "analyticsId": analytics_id})
        except Exception as exc:
            print(f"[nef] warning: NWDAF register failed: {exc}")

        self._send_json(201, {
            "self": f"/nnef-analyticsexposure/v1/subscriptions/{sub_id}",
            "subscriptionId": sub_id,
        })

    def _relay_nwdaf_notification(self):
        """Pushed by the NWDAF emulator. Forward to whichever AF subscribed
        analytics for this gpsi."""
        body = self._read_json()
        gpsi = body.get("gpsi")
        forwarded = 0
        for sub in ANALYTICS_SUBSCRIPTIONS.values():
            if sub["gpsi"] == gpsi and sub["notificationUri"]:
                try:
                    _post(sub["notificationUri"], body)
                    forwarded += 1
                except Exception as exc:
                    print(f"[nef] warning: notify {sub['notificationUri']} failed: {exc}")
        self._send_json(200, {"forwarded": forwarded})


if __name__ == "__main__":
    serve(NefHandler, CP_NS_IP, NEF_PORT, "NEF")
    import time
    while True:
        time.sleep(3600)
