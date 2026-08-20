#!/usr/bin/env python3
"""
run_experiment.py -- launches core services + fleet, runs one condition, tears down.

  D0  no_qod    -- AFs are never started; fleet runs best-effort only, nothing
                    is ever promoted. True floor baseline.
  D1  reactive  -- af_shuttle_emergency.py in TRIGGER_MODE=reactive: fires
                    only once shuttle_app reports a confirmed hard GPS-loss.
  D2  predictive-- af_shuttle_emergency.py in TRIGGER_MODE=predictive: fires
                    off the NWDAF emulator's analytics threshold-crossing,
                    ahead of the hard-loss event. The contribution condition.
  D3  concurrent-- two shuttles (1 and 2) go anomalous with an overlapping
                    window (t=10s and t=15s), exercising PCF pre-emption
                    between two concurrent GBR requests.

Run as root -- tc/iptables/ip netns all require it. setup_control_plane.sh
must have been run already.

Usage:
  sudo python3 run_experiment.py D2 --duration 90
"""
import argparse
import os
import signal
import subprocess
import time

HERE = os.path.dirname(os.path.abspath(__file__))
NS = "ns_cp"

CORE_SERVICES = ["nef_service.py", "pcf_service.py", "nwdaf_analytics_emulator.py"]

SHUTTLE_PORTS = {f"shuttle-{i}": 9000 + i for i in range(1, 6)}
XR = {"xr-1": 9011, "xr-2": 9012}
DRONES = {"drone-1": 9021, "drone-2": 9022}

procs = []


def spawn(cmd, env_overrides=None, in_ns_cp=False):
    env = os.environ.copy()
    env.update(env_overrides or {})
    full_cmd = (["ip", "netns", "exec", NS] if in_ns_cp else []) + cmd
    p = subprocess.Popen(full_cmd, cwd=HERE, env=env)
    procs.append(p)
    return p


def start_core(condition):
    print(f"[run_experiment] starting core services for {condition}")
    for script in CORE_SERVICES:
        spawn(["python3", script], in_ns_cp=True)
    time.sleep(2)

    spawn(["python3", "smf_upf_enforcer.py"])  # root ns -- upfgtp only exists there
    time.sleep(1)

    if condition == "D0":
        print("[run_experiment] D0: AFs intentionally NOT started -- no QoD path exists at all")
        return None

    trigger_mode = "predictive" if condition in ("D2", "D3") else "reactive"
    spawn(["python3", "af_shuttle_emergency.py"], {"TRIGGER_MODE": trigger_mode}, in_ns_cp=True)
    spawn(["python3", "af_xr_service.py"], in_ns_cp=True)
    time.sleep(2)
    return trigger_mode


def start_fleet(condition, trigger_mode):
    for sid, port in SHUTTLE_PORTS.items():
        env = {"SHUTTLE_ID": sid, "PORT": str(port), "TRIGGER_MODE": trigger_mode or "predictive"}
        if condition == "D3" and sid in ("shuttle-1", "shuttle-2"):
            env["FORCED_GPS_LOSS_T"] = "10" if sid == "shuttle-1" else "15"
            env["RECOVERY_AFTER_S"] = "20"
        elif condition in ("D1", "D2") and sid == "shuttle-3":
            env["FORCED_GPS_LOSS_T"] = "10"
            env["RECOVERY_AFTER_S"] = "20"
        spawn(["python3", "shuttle_app.py"], env)

    for xid, port in XR.items():
        spawn(["python3", "xr_app.py"], {"XR_ID": xid, "PORT": str(port)})

    for did, port in DRONES.items():
        spawn(["python3", "drone_app.py"], {"DRONE_ID": did, "PORT": str(port)})


def teardown():
    print("[run_experiment] tearing down")
    for p in procs:
        try:
            p.send_signal(signal.SIGTERM)
        except ProcessLookupError:
            pass
    time.sleep(1)
    for p in procs:
        if p.poll() is None:
            p.kill()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("condition", choices=["D0", "D1", "D2", "D3"])
    parser.add_argument("--duration", type=int, default=90)
    args = parser.parse_args()

    if os.geteuid() != 0:
        raise SystemExit("run as root -- tc/iptables/ip netns all need it")

    try:
        trigger_mode = start_core(args.condition)
        start_fleet(args.condition, trigger_mode)
        print(f"[run_experiment] {args.condition} running for {args.duration}s ...")
        time.sleep(args.duration)
    finally:
        teardown()


if __name__ == "__main__":
    main()
