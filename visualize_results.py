#!/usr/bin/env python3
"""
visualize_results.py -- produces exactly THREE combined PNGs, one per data
story, never one-file-per-shuttle:

  1. fig_training_ALL.png
     training_log.csv -> LSTM training convergence, all shuttles, one figure.

  2. fig_<gpsi>_throughput_baseline_vs_anomaly.png
     throughput_log.csv + injection_log.csv + pcf_events.csv -> ONE shuttle's
     real measured Mbps across baseline -> GPS-loss injection -> recovery.
     Shaded band = ground truth (when the GPS loss was actually happening).
     Vertical markers = when the AF actually requested/released QoD.
     Which shuttle: `python3 visualize_results.py shuttle-3` (default shuttle-1).

  3. fig_fleet_throughput.png
     throughput_log.csv -> every UE's real measured Mbps, same timeline --
     this is the one that shows what the QoD reallocation cost everyone else.

Usage:
  python3 visualize_results.py              # highlights shuttle-1
  python3 visualize_results.py shuttle-3     # highlights shuttle-3 instead
"""
import csv
import sys
from collections import defaultdict

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from common import UE_REGISTRY

# -- paper-ready styling, applied globally ---------------------------------
plt.rcParams.update({
    "figure.dpi": 150,
    "savefig.dpi": 300,
    "font.size": 11,
    "axes.titlesize": 12,
    "axes.labelsize": 11,
    "legend.fontsize": 9,
    "axes.grid": True,
    "grid.alpha": 0.25,
    "axes.spines.top": False,
    "axes.spines.right": False,
    "axes.edgecolor": "#333333",
    "font.family": "sans-serif",
})
COLOR_MAIN = "#1f4e8c"
COLOR_GROUND_TRUTH = "#f6ad55"
KIND_COLOR = {"shuttle": "#1f4e8c", "xr": "#805ad5", "drone": "#718096"}
SHUTTLE_PALETTE = {
    "shuttle-1": "#1f4e8c",  # kept bold/dark -- the emergency shuttle, drawn thicker anyway
    "shuttle-2": "#38a169",  # green
    "shuttle-3": "#dd6b20",  # orange
    "shuttle-4": "#c53030",  # red
    "shuttle-5": "#d69e2e",  # gold
}

TRAINING_CSV = "training_log.csv"
THROUGHPUT_CSV = "throughput_log.csv"
GROUND_TRUTH_CSV = "injection_log.csv"
PCF_EVENTS_CSV = "pcf_events.csv"

IP_TO_GPSI = {info["uesimtun_ip"]: gpsi for gpsi, info in UE_REGISTRY.items() if info.get("uesimtun_ip")}
GPSI_TO_IP = {gpsi: info["uesimtun_ip"] for gpsi, info in UE_REGISTRY.items() if info.get("uesimtun_ip")}


def _try_load(path, loader, label):
    try:
        with open(path) as f:
            return loader(f)
    except FileNotFoundError:
        print(f"[visualize] {path} not found -- skipping {label}")
        return None


# ------------------------------------------------------- 1. LSTM training
def plot_training():
    def load(f):
        by_gpsi_run = defaultdict(lambda: defaultdict(dict))
        for row in csv.DictReader(f):
            by_gpsi_run[row["gpsi"]][row["run_id"]][int(row["epoch"])] = float(row["loss"])
        return by_gpsi_run

    data = _try_load(TRAINING_CSV, load, "LSTM training plot")
    if not data:
        return

    gpsis = sorted(data.keys())
    n = len(gpsis)
    fig, axes = plt.subplots(1, n, figsize=(4.2 * n, 4), sharey=True)
    if n == 1:
        axes = [axes]

    for ax, gpsi in zip(axes, gpsis):
        runs = data[gpsi]
        latest_run = max(runs.keys(), key=float)
        epochs = sorted(runs[latest_run])
        losses = [runs[latest_run][e] for e in epochs]
        ax.plot(epochs, losses, linewidth=2, color=COLOR_MAIN)
        ax.set_yscale("log")
        ax.set_xlabel("Epoch")
        ax.set_title(gpsi, fontweight="bold")
    axes[0].set_ylabel("Training loss (MSE, log scale)")

    fig.suptitle("LSTM Autoencoder Training Convergence -- All Shuttles", fontweight="bold")
    fig.tight_layout()
    fig.savefig("fig_training_ALL.png", bbox_inches="tight")
    plt.close(fig)
    print("[visualize] wrote fig_training_ALL.png")


# --------------------------------------------- 2. single-shuttle throughput
def _load_ground_truth_intervals(gpsi):
    def load(f):
        events = sorted((float(r["timestamp"]), r["action"]) for r in csv.DictReader(f) if r["gpsi"] == gpsi)
        intervals, onset = [], None
        for ts, action in events:
            if action == "ON":
                onset = ts
            elif action == "OFF" and onset is not None:
                intervals.append((onset, ts))
                onset = None
        if onset is not None:
            intervals.append((onset, float("inf")))
        return intervals

    return _try_load(GROUND_TRUTH_CSV, load, "ground-truth shading") or []


def plot_shuttle_throughput(gpsi, pcf_events_by_gpsi):
    target_ip = GPSI_TO_IP.get(gpsi)
    if not target_ip:
        print(f"[visualize] no uesimtun_ip known for {gpsi} -- skipping single-shuttle throughput plot")
        return

    def load(f):
        return sorted((float(r["timestamp"]), float(r["mbps"]))
                      for r in csv.DictReader(f) if r["source_ip"] == target_ip)

    pts = _try_load(THROUGHPUT_CSV, load, f"{gpsi} throughput plot")
    if not pts:
        return

    t0 = pts[0][0]
    xs = [t - t0 for t, _ in pts]
    ys = [m for _, m in pts]

    fig, ax = plt.subplots(figsize=(10, 4.5))
    ax.plot(xs, ys, color=COLOR_MAIN, linewidth=1.3, zorder=3)

    for onset, offset in _load_ground_truth_intervals(gpsi):
        rel_onset, rel_offset = onset - t0, (offset - t0 if offset != float("inf") else xs[-1])
        if rel_offset < xs[0] or rel_onset > xs[-1]:
            continue  # stale interval from an earlier session (injection_log.csv
                      # accumulates across runs) -- entirely outside this run's
                      # actual data range, would otherwise blow out the x-axis
        ax.axvspan(max(rel_onset, xs[0]), min(rel_offset, xs[-1]), color=COLOR_GROUND_TRUTH,
                   alpha=0.25, zorder=1, label="Actual GPS-loss window")

    for e in pcf_events_by_gpsi.get(gpsi, []):
        x = e["t"] - t0
        if x < 0 or x > xs[-1]:
            continue
        color = "#2f855a" if e["action"] == "ADMIT" else "#742a2a"
        ax.axvline(x, color=color, linestyle=":", linewidth=1.3, zorder=2)
        ax.annotate(e["action"], (x, ax.get_ylim()[1] * 0.92), fontsize=8, color=color, rotation=90, va="top")

    ax.set_xlabel("Time (s)")
    ax.set_ylabel("Measured throughput (Mbps)")
    ax.set_title(f"{gpsi}: Throughput \u2014 Baseline vs. GPS-Loss Injection vs. Recovery", fontweight="bold")
    handles, labels = ax.get_legend_handles_labels()
    if handles:
        by_label = dict(zip(labels, handles))
        ax.legend(by_label.values(), by_label.keys(), loc="upper right", framealpha=0.9)
    fig.tight_layout()
    out = f"fig_{gpsi}_throughput_baseline_vs_anomaly.png"
    fig.savefig(out)
    plt.close(fig)
    print(f"[visualize] wrote {out}")


# -------------------------------------------------- pcf events (shared use)
def load_pcf_events():
    def load(f):
        events_by_gpsi = defaultdict(list)
        for row in csv.DictReader(f):
            events_by_gpsi[row["gpsi"]].append({
                "t": float(row["timestamp"]), "action": row["action"],
            })
        return events_by_gpsi

    return _try_load(PCF_EVENTS_CSV, load, "AF event markers") or {}


# ------------------------------------------------------ 3. fleet throughput
def plot_fleet_throughput(pcf_events_by_gpsi):
    def load(f):
        by_gpsi = defaultdict(list)
        for row in csv.DictReader(f):
            gpsi = IP_TO_GPSI.get(row["source_ip"])
            if gpsi is None:
                continue  # not one of our known UEs -- e.g. stray host traffic
            by_gpsi[gpsi].append((float(row["timestamp"]), float(row["mbps"])))
        return by_gpsi

    data = _try_load(THROUGHPUT_CSV, load, "fleet throughput plot")
    if not data:
        return

    all_t = [t for series in data.values() for t, _ in series]
    t0 = min(all_t)
    x_max = max(all_t) - t0

    fig, ax = plt.subplots(figsize=(11, 5.5))
    for gpsi, series in sorted(data.items()):
        series.sort()
        kind = UE_REGISTRY.get(gpsi, {}).get("kind", "unknown")
        color = SHUTTLE_PALETTE.get(gpsi) or KIND_COLOR.get(kind, "#000000")
        xs = [t - t0 for t, _ in series]
        ys = [m for _, m in series]
        ax.plot(xs, ys, label=f"{gpsi} ({kind})", color=color,
                linewidth=2.2 if gpsi == "shuttle-1" else (1.4 if kind == "shuttle" else 1.0),
                alpha=1.0 if gpsi == "shuttle-1" else 0.8)

    for i, e in enumerate(pcf_events_by_gpsi.get("shuttle-1", [])):
        x = e["t"] - t0
        if x < 0 or x > x_max:
            continue  # stale event from an earlier session -- outside this run's data range
        color = "#2f855a" if e["action"] == "ADMIT" else "#742a2a"
        ax.axvline(x, color=color, linestyle=":", linewidth=1.3)
        # alternate label height so consecutive close-together events
        # (e.g. a real ADMIT/RELEASE followed by a false-alarm pair) don't
        # overlap into unreadable stacked text
        y_frac = 0.95 if i % 2 == 0 else 0.75
        ax.annotate(f"shuttle-1: {e['action']}", (x, ax.get_ylim()[1] * y_frac),
                    fontsize=8, color=color, rotation=90, va="top")

    ax.set_xlabel("Time (s)")
    ax.set_ylabel("Real measured throughput (Mbps)")
    ax.set_title("Fleet-wide Measured Throughput -- Before/After QoD Reallocation", fontweight="bold")
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.12), fontsize=8, ncol=4, framealpha=0.9)
    fig.tight_layout()
    fig.savefig("fig_fleet_throughput.png", bbox_inches="tight")
    plt.close(fig)
    print("[visualize] wrote fig_fleet_throughput.png")


def main():
    target_gpsi = sys.argv[1] if len(sys.argv) > 1 else "shuttle-1"
    pcf_events_by_gpsi = load_pcf_events()

    plot_training()
    plot_shuttle_throughput(target_gpsi, pcf_events_by_gpsi)
    plot_fleet_throughput(pcf_events_by_gpsi)


if __name__ == "__main__":
    main()
