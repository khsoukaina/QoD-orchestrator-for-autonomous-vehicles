#!/usr/bin/env python3
"""
plot_repeat_summary.py -- aggregates repeat_summary.csv (one row per
repetition, written by repeat_fleet_benchmark.sh) into publication-ready
summary figures: mean +/- std for the key metrics, plus a spaghetti overlay
of every repetition's shuttle-1 throughput curve aligned to its own onset.

Usage:
  python3 plot_repeat_summary.py
"""
import csv
import glob
import random
import statistics as stats

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from common import UE_REGISTRY

SHUTTLE_IP = UE_REGISTRY["shuttle-1"]["uesimtun_ip"]

plt.rcParams.update({
    "figure.dpi": 150, "savefig.dpi": 300, "font.size": 11,
    "axes.grid": True, "grid.alpha": 0.25,
    "axes.spines.top": False, "axes.spines.right": False,
    "axes.edgecolor": "#333333", "font.family": "sans-serif",
})


def load_summary():
    with open("repeat_summary.csv") as f:
        return list(csv.DictReader(f))


def _floats(rows, key):
    out = []
    for r in rows:
        v = r.get(key, "")
        if v not in ("", None):
            try:
                out.append(float(v))
            except ValueError:
                pass
    return out


def _dot_plot(ax, vals, label, color, unit=""):
    """Dispersion plot zoomed on the actual data range -- much clearer than a
    bar-to-zero for repeatability data, where the whole point is to see the
    spread of individual runs, not compare against a zero baseline."""
    if not vals:
        ax.set_title(f"{label}\n(no data)", fontweight="bold")
        ax.set_xticks([])
        return
    mean = stats.mean(vals)
    sd = stats.stdev(vals) if len(vals) > 1 else 0.0
    n = len(vals)

    # small horizontal jitter so overlapping points are still visible
    rng = random.Random(42)
    xs = [rng.uniform(-0.08, 0.08) for _ in vals]

    ax.axhspan(mean - sd, mean + sd, color=color, alpha=0.15, zorder=1, label="\u00b11 std dev")
    ax.axhline(mean, color=color, linewidth=2, zorder=2, label="mean")
    ax.scatter(xs, vals, color="#742a2a", alpha=0.75, zorder=3, s=45,
               edgecolor="white", linewidth=0.5, label="individual runs")

    # zoom the y-axis on the data itself, with generous padding -- this is
    # the fix: a bar-to-zero buries a tight cluster near the top and hides
    # the very spread the figure is supposed to show
    span = max(sd * 4, (max(vals) - min(vals)) * 1.5, abs(mean) * 0.02, 1e-6)
    ax.set_ylim(mean - span, mean + span)
    ax.set_xlim(-0.5, 0.5)
    ax.set_xticks([])
    ax.set_ylabel(unit)
    ax.set_title(f"{label}\n(n={n}, mean={mean:.2f} \u00b1 {sd:.2f})", fontweight="bold")


def plot_metric_bars(rows):
    metrics = [
        ("admit_delay_s", "ADMIT delay", "seconds"),
        ("shuttle1_peak_mbps", "shuttle-1 peak throughput", "Mbps"),
    ]
    xr_compression = []
    for r in rows:
        try:
            b, d = float(r["xr1_baseline_mbps"]), float(r["xr1_during_mbps"])
            if b:
                xr_compression.append(100 * (b - d) / b)
        except (ValueError, KeyError):
            pass

    fig, axes = plt.subplots(1, 3, figsize=(14, 5))
    colors = ["#1f4e8c", "#2f855a", "#805ad5"]
    for ax, (key, label, unit), color in zip(axes[:2], metrics, colors):
        vals = _floats(rows, key)
        _dot_plot(ax, vals, label, color, unit)

    _dot_plot(axes[2], xr_compression, "xr-1 compression", colors[2], "%")
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", bbox_to_anchor=(0.5, 0.02), ncol=3, framealpha=0.9)

    fig.suptitle("Repeatability Across Runs (n=10) \u2014 y-axis zoomed on actual data range", fontweight="bold", y=1.02)
    fig.tight_layout(rect=[0, 0.06, 1, 1])
    fig.savefig("fig_repeat_summary_bars.png", bbox_inches="tight")
    plt.close(fig)
    print("[plot] wrote fig_repeat_summary_bars.png")


def plot_spaghetti():
    run_files = sorted(glob.glob("repeat_run*_throughput.csv"))
    if not run_files:
        print("[plot] no repeat_run*_throughput.csv found -- skipping spaghetti overlay")
        return

    fig, ax = plt.subplots(figsize=(11, 5.5))
    for f in run_files:
        run_id = f.replace("repeat_run", "").replace("_throughput.csv", "")
        inj_file = f"repeat_run{run_id}_injection.csv"
        onset = None
        try:
            with open(inj_file) as inf:
                for row in csv.DictReader(inf):
                    if row["gpsi"] == "shuttle-1" and row["action"] == "ON":
                        onset = float(row["timestamp"])
                        break
        except FileNotFoundError:
            continue
        if onset is None:
            continue

        pts = []
        with open(f) as tf:
            for row in csv.DictReader(tf):
                if row["source_ip"] == SHUTTLE_IP:
                    pts.append((float(row["timestamp"]) - onset, float(row["mbps"])))
        pts.sort()
        if pts:
            xs, ys = zip(*pts)
            ax.plot(xs, ys, alpha=0.5, linewidth=1.2, label=f"run {run_id}")

    ax.axvline(0, color="black", linewidth=1.2, label="Onset")
    ax.set_xlabel("Time relative to real GPS-loss onset (s)")
    ax.set_ylabel("shuttle-1 measured throughput (Mbps)")
    ax.set_title("shuttle-1 Throughput Across All Repetitions (overlaid)", fontweight="bold")
    ax.legend(loc="upper right", fontsize=7, ncol=2)
    fig.tight_layout()
    fig.savefig("fig_repeat_spaghetti.png", bbox_inches="tight")
    plt.close(fig)
    print("[plot] wrote fig_repeat_spaghetti.png")


def main():
    rows = load_summary()
    if not rows:
        print("[plot] repeat_summary.csv is empty")
        return
    plot_metric_bars(rows)
    plot_spaghetti()


if __name__ == "__main__":
    main()
