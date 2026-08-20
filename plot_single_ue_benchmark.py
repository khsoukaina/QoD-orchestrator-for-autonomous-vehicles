#!/usr/bin/env python3
"""
plot_single_ue_benchmark.py -- two side-by-side panels: left is the no-QoD
baseline alone, right overlays reactive vs. predictive with their trigger
timing annotated directly. Aligned to each condition's own real GPS-loss
onset (t=0). This isolates detection/reaction timing only -- no fleet
contention confound.

Reads bench_<mode>_throughput.csv, bench_<mode>_af_events.csv,
bench_<mode>_injection.csv (written by single_ue_benchmark.sh).

Usage:
  python3 plot_single_ue_benchmark.py
"""
import csv
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from common import UE_REGISTRY

MODES = ["no-qod", "reactive", "predictive"]
MODE_COLOR = {"no-qod": "#718096", "reactive": "#dd6b20", "predictive": "#2f855a"}
MODE_LABEL = {"no-qod": "No QoD (baseline)", "reactive": "Reactive (D1)", "predictive": "Predictive (D2, ours)"}

SHUTTLE_IP = UE_REGISTRY["shuttle-1"]["uesimtun_ip"]

plt.rcParams.update({
    "figure.dpi": 150, "savefig.dpi": 300, "font.size": 11,
    "axes.grid": True, "grid.alpha": 0.25,
    "axes.spines.top": False, "axes.spines.right": False,
    "axes.edgecolor": "#333333", "font.family": "sans-serif",
})


def load_injection_onset(mode):
    try:
        with open(f"bench_{mode}_injection.csv") as f:
            for row in csv.DictReader(f):
                if row["gpsi"] == "shuttle-1" and row["action"] == "ON":
                    return float(row["timestamp"])
    except FileNotFoundError:
        pass
    return None


def load_throughput(mode):
    try:
        with open(f"bench_{mode}_throughput.csv") as f:
            return sorted((float(r["timestamp"]), float(r["mbps"]))
                          for r in csv.DictReader(f) if r["source_ip"] == SHUTTLE_IP)
    except FileNotFoundError:
        print(f"[plot] bench_{mode}_throughput.csv not found -- skipping {mode}")
        return None


def load_request_time(mode):
    """First REQUEST event for shuttle-1 in this condition's AF log --
    i.e. the moment the AF actually asked NEF for QoD."""
    try:
        with open(f"bench_{mode}_af_events.csv") as f:
            for row in csv.DictReader(f):
                if row["gpsi"] == "shuttle-1" and row["event"] == "REQUEST":
                    return float(row["timestamp"])
    except FileNotFoundError:
        pass
    return None


def _plot_condition(ax, mode, onset, pts, show_marker=True):
    xs = [t - onset for t, _ in pts]
    ys = [m for _, m in pts]
    ax.plot(xs, ys, label=MODE_LABEL[mode], color=MODE_COLOR[mode], linewidth=1.8)
    ax.axvline(0, color="black", linestyle="-", linewidth=1.2, zorder=1)

    margin = None
    if show_marker:
        request_t = load_request_time(mode)
        if request_t is not None:
            x = request_t - onset
            ax.axvline(x, color=MODE_COLOR[mode], linestyle=":", linewidth=1.3, alpha=0.85)
            ax.annotate(f"{mode}\n+{x:.2f}s", (x, ax.get_ylim()[1] * 0.9 if ax.get_ylim()[1] else 1),
                        fontsize=8, color=MODE_COLOR[mode], rotation=90, va="top")
            margin = x
    return margin


def main():
    data = {}
    summary = []
    for mode in MODES:
        onset = load_injection_onset(mode)
        pts = load_throughput(mode)
        data[mode] = (onset, pts)

    fig, (ax_without, ax_with) = plt.subplots(1, 2, figsize=(16, 5.5), sharey=True)

    # -- left panel: without our approach (no QoD mechanism active at all)
    onset, pts = data["no-qod"]
    if onset is not None and pts:
        _plot_condition(ax_without, "no-qod", onset, pts, show_marker=False)
        summary.append(("no-qod", None))
    ax_without.set_title("Sans QoD (baseline)", fontweight="bold")
    ax_without.set_xlabel("Time relative to real GPS-loss onset (s)")
    ax_without.set_ylabel("shuttle-1 measured throughput (Mbps)")
    ax_without.legend(loc="upper right", framealpha=0.9)

    # -- right panel: with our approach -- reactive and predictive overlaid
    #    so the timing difference between them is directly comparable
    for mode in ("reactive", "predictive"):
        onset, pts = data[mode]
        if onset is None or not pts:
            summary.append((mode, None))
            continue
        margin = _plot_condition(ax_with, mode, onset, pts, show_marker=True)
        summary.append((mode, margin))
    ax_with.set_title("Avec QoD (r\u00e9actif vs. pr\u00e9dictif)", fontweight="bold")
    ax_with.set_xlabel("Time relative to real GPS-loss onset (s)")
    ax_with.legend(loc="upper right", framealpha=0.9)

    fig.suptitle("Single-UE Benchmark -- No Fleet Contention "
                  "(isolates detection/reaction timing only)", fontweight="bold", y=1.03)
    fig.tight_layout()
    fig.savefig("fig_single_ue_benchmark.png", bbox_inches="tight")
    plt.close(fig)
    print("[plot] wrote fig_single_ue_benchmark.png")

    print("\n=== QoD request timing relative to real GPS-loss onset ===")
    for mode, margin in summary:
        if margin is None:
            print(f"{mode:12s}: no QoD request recorded (expected for no-qod)")
        else:
            sign = "BEFORE" if margin < 0 else "after"
            print(f"{mode:12s}: QoD requested {abs(margin):.2f}s {sign} real onset")


if __name__ == "__main__":
    main()
