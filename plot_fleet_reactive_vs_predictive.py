#!/usr/bin/env python3
"""
plot_fleet_reactive_vs_predictive.py -- compares D1 (reactive) vs D2
(predictive) under REAL fleet contention (all 9 UEs live), not isolation.
Produces a two-panel side-by-side fleet throughput comparison, plus prints
the key trade-off: predictive protects shuttle-1 sooner, but that same
earlier ADMIT means everyone else's compression window is correspondingly
longer (RELEASE timing follows the real anomaly clearing, not detection,
so it's essentially unaffected by trigger mode).

Reads fleetcompare_<mode>_throughput.csv, fleetcompare_<mode>_pcf_events.csv,
fleetcompare_<mode>_injection.csv for mode in (reactive, predictive).

Usage:
  python3 plot_fleet_reactive_vs_predictive.py
"""
import csv
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from common import UE_REGISTRY

MODES = ["reactive", "predictive"]
MODE_TITLE = {"reactive": "Reactive (D1)", "predictive": "Predictive (D2, ours)"}
KIND_COLOR = {"shuttle": "#1f4e8c", "xr": "#805ad5", "drone": "#718096"}
SHUTTLE_PALETTE = {
    "shuttle-1": "#1f4e8c", "shuttle-2": "#38a169", "shuttle-3": "#dd6b20",
    "shuttle-4": "#c53030", "shuttle-5": "#d69e2e",
}
IP_TO_GPSI = {info["uesimtun_ip"]: gpsi for gpsi, info in UE_REGISTRY.items() if info.get("uesimtun_ip")}

plt.rcParams.update({
    "figure.dpi": 150, "savefig.dpi": 300, "font.size": 11,
    "axes.grid": True, "grid.alpha": 0.25,
    "axes.spines.top": False, "axes.spines.right": False,
    "axes.edgecolor": "#333333", "font.family": "sans-serif",
})


def load_throughput(mode):
    by_gpsi = {}
    with open(f"fleetcompare_{mode}_throughput.csv") as f:
        for row in csv.DictReader(f):
            gpsi = IP_TO_GPSI.get(row["source_ip"])
            if gpsi is None:
                continue
            by_gpsi.setdefault(gpsi, []).append((float(row["timestamp"]), float(row["mbps"])))
    return by_gpsi


def load_onset(mode):
    with open(f"fleetcompare_{mode}_injection.csv") as f:
        for row in csv.DictReader(f):
            if row["gpsi"] == "shuttle-1" and row["action"] == "ON":
                return float(row["timestamp"])
    return None


def load_admit_release(mode):
    admit_t = release_t = None
    with open(f"fleetcompare_{mode}_pcf_events.csv") as f:
        for row in csv.DictReader(f):
            if row["gpsi"] != "shuttle-1":
                continue
            if row["action"] == "ADMIT" and admit_t is None:
                admit_t = float(row["timestamp"])
            elif row["action"] == "RELEASE":
                release_t = float(row["timestamp"])
    return admit_t, release_t


def main():
    fig, axes = plt.subplots(1, 2, figsize=(16, 5.5), sharey=True)
    summary = {}

    for ax, mode in zip(axes, MODES):
        onset = load_onset(mode)
        data = load_throughput(mode)
        admit_t, release_t = load_admit_release(mode)

        for gpsi, series in sorted(data.items()):
            series.sort()
            kind = UE_REGISTRY.get(gpsi, {}).get("kind", "unknown")
            color = SHUTTLE_PALETTE.get(gpsi) or KIND_COLOR.get(kind, "#000000")
            xs = [t - onset for t, _ in series]
            ys = [m for _, m in series]
            ax.plot(xs, ys, label=f"{gpsi} ({kind})", color=color,
                    linewidth=2.2 if gpsi == "shuttle-1" else 1.2,
                    alpha=1.0 if gpsi == "shuttle-1" else 0.75)

        if admit_t is not None:
            ax.axvline(admit_t - onset, color="#2f855a", linestyle=":", linewidth=1.5)
            ax.annotate(f"ADMIT +{admit_t - onset:.2f}s", (admit_t - onset, ax.get_ylim()[1] * 0.9),
                        fontsize=8, color="#2f855a", rotation=90, va="top")
        if release_t is not None:
            ax.axvline(release_t - onset, color="#742a2a", linestyle=":", linewidth=1.5)
            ax.annotate(f"RELEASE +{release_t - onset:.2f}s", (release_t - onset, ax.get_ylim()[1] * 0.9),
                        fontsize=8, color="#742a2a", rotation=90, va="top")

        ax.set_title(MODE_TITLE[mode], fontweight="bold")
        ax.set_xlabel("Time relative to real GPS-loss onset (s)")
        if admit_t is not None and release_t is not None:
            summary[mode] = {"admit_delay": admit_t - onset, "window": release_t - admit_t}

    axes[0].set_ylabel("Real measured throughput (Mbps)")
    axes[0].legend(loc="upper right", fontsize=7, ncol=2)
    fig.suptitle("Fleet-wide Comparison Under Real Contention: Reactive vs. Predictive", fontweight="bold", y=1.02)
    fig.tight_layout()
    fig.savefig("fig_fleet_reactive_vs_predictive.png", bbox_inches="tight")
    plt.close(fig)
    print("[plot] wrote fig_fleet_reactive_vs_predictive.png")

    print("\n=== Trade-off summary ===")
    for mode in MODES:
        s = summary.get(mode)
        if s:
            print(f"{mode:12s}: ADMIT at +{s['admit_delay']:.2f}s, "
                  f"fleet compressed for {s['window']:.2f}s (ADMIT->RELEASE)")
    if "reactive" in summary and "predictive" in summary:
        d_admit = summary["reactive"]["admit_delay"] - summary["predictive"]["admit_delay"]
        d_window = summary["predictive"]["window"] - summary["reactive"]["window"]
        print(f"\nPredictive protects shuttle-1 {d_admit:.2f}s sooner, "
              f"at the cost of {d_window:.2f}s more compression time for the rest of the fleet.")


if __name__ == "__main__":
    main()
