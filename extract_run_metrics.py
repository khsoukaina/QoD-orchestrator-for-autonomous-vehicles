#!/usr/bin/env python3
"""
extract_run_metrics.py -- reads the CURRENT run's throughput_log.csv,
injection_log.csv, and pcf_events.csv (called right after one repetition,
before the next one clears them) and prints ONE CSV row of summary metrics
for that repetition. Used by repeat_fleet_benchmark.sh to build
repeat_summary.csv across N runs.

Usage:
  python3 extract_run_metrics.py <run_id>
"""
import csv
import sys

from common import UE_REGISTRY

run_id = sys.argv[1] if len(sys.argv) > 1 else "?"

SHUTTLE_IP = UE_REGISTRY["shuttle-1"]["uesimtun_ip"]
XR_IP = UE_REGISTRY["xr-1"]["uesimtun_ip"]


def load_onset_release():
    onset = release = None
    try:
        with open("injection_log.csv") as f:
            for row in csv.DictReader(f):
                if row["gpsi"] != "shuttle-1":
                    continue
                if row["action"] == "ON" and onset is None:
                    onset = float(row["timestamp"])
                elif row["action"] == "OFF":
                    release = float(row["timestamp"])
    except FileNotFoundError:
        pass
    return onset, release


def load_admit(onset):
    admit_t = chain_ms = None
    try:
        with open("pcf_events.csv") as f:
            for row in csv.DictReader(f):
                if row["gpsi"] != "shuttle-1" or row["action"] != "ADMIT":
                    continue
                t = float(row["timestamp"])
                if onset is not None and t < onset - 2:
                    continue  # a stale ADMIT from before this run's onset
                if admit_t is None:
                    admit_t = t
                    chain_ms = row["chain_ms"]
    except FileNotFoundError:
        pass
    return admit_t, chain_ms


def load_throughput(ip):
    pts = []
    try:
        with open("throughput_log.csv") as f:
            for row in csv.DictReader(f):
                if row["source_ip"] == ip:
                    pts.append((float(row["timestamp"]), float(row["mbps"])))
    except FileNotFoundError:
        pass
    return sorted(pts)


def avg(vals):
    return sum(vals) / len(vals) if vals else float("nan")


def main():
    onset, release = load_onset_release()
    admit_t, chain_ms = load_admit(onset)
    admit_delay = (admit_t - onset) if (admit_t is not None and onset is not None) else ""

    shuttle_pts = load_throughput(SHUTTLE_IP)
    xr_pts = load_throughput(XR_IP)

    def before(pts):
        return [m for t, m in pts if onset is not None and t < onset]

    def during(pts):
        return [m for t, m in pts if onset is not None and release is not None and onset <= t <= release]

    shuttle_baseline = avg(before(shuttle_pts))
    during_shuttle = during(shuttle_pts)
    shuttle_peak = max(during_shuttle) if during_shuttle else float("nan")
    xr_baseline = avg(before(xr_pts))
    xr_during = avg(during(xr_pts))

    print(f"{run_id},{admit_delay},{shuttle_baseline:.3f},{shuttle_peak:.3f},"
          f"{xr_baseline:.3f},{xr_during:.3f},{chain_ms or ''}")


if __name__ == "__main__":
    main()
