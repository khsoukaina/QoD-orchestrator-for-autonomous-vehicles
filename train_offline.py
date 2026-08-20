#!/usr/bin/env python3
"""
train_offline.py -- trains a fresh LSTM autoencoder per shuttle from
COLLECTED data (telemetry_log.csv) rather than online self-calibration, and
evaluates it against REAL ground truth (injection_log.csv -- the actual
ON/OFF times you triggered) to get real precision/recall/F1/accuracy
numbers. This is what "accuracy of the LSTM model" honestly means here:
there's no accuracy without ground truth, and injection_log.csv is exactly
that.

Requires: telemetry_log.csv (raw features, all states) and injection_log.csv
(ON/OFF ground truth) already collected -- run the data-collection sequence
first (see the runbook).

Trains only on windows that fall in a NOMINAL stretch (the correct way to
train an anomaly-detection autoencoder -- it must never see anomalous data
during training, or "anomalous" stops meaning anything to it). Evaluates on
every window across the whole run, nominal and anomalous both.

Saves the trained model + calibration stats to models/<gpsi>.pt, so
nwdaf_analytics_emulator.py can load it instead of calibrating online (see
PRETRAINED_MODEL_DIR in that file).

Usage:
  python3 train_offline.py                # every shuttle found in the data
  python3 train_offline.py shuttle-1       # just one
"""
import csv
import os
import sys
import time
from collections import defaultdict

import torch
import torch.nn as nn
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from nwdaf_analytics_emulator import LSTMAutoencoder, SEQ_LEN, FEATURES

# -- paper-ready styling, applied globally --------------------------------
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
COLOR_ERROR = "#1f4e8c"       # deep blue -- reconstruction error
COLOR_THRESHOLD = "#c53030"   # red -- threshold line
COLOR_ANOMALY_SPAN = "#f6ad55"  # warm orange shading -- more visible than pale pink at small sizes
COLOR_LOSS = "#1f4e8c"

TELEMETRY_CSV = "telemetry_log.csv"
GROUND_TRUTH_CSV = "injection_log.csv"
TRAINING_LOG_CSV = "offline_training_log.csv"
METRICS_CSV = "offline_metrics_summary.csv"
MODEL_DIR = "models"
EPOCHS = 60


def load_telemetry():
    by_gpsi = defaultdict(list)
    with open(TELEMETRY_CSV) as f:
        for row in csv.DictReader(f):
            by_gpsi[row["gpsi"]].append((
                float(row["timestamp"]),
                float(row["precision_gps_proxy"]),
                float(row["lidar_mbps"]),
            ))
    for gpsi in by_gpsi:
        by_gpsi[gpsi].sort(key=lambda r: r[0])
    return by_gpsi


def load_ground_truth():
    """gpsi -> list of (on_ts, off_ts) intervals. An ON with no matching OFF
    yet extends to +inf (still anomalous at end of collection)."""
    events_by_gpsi = defaultdict(list)
    try:
        with open(GROUND_TRUTH_CSV) as f:
            for row in csv.DictReader(f):
                events_by_gpsi[row["gpsi"]].append((float(row["timestamp"]), row["action"]))
    except FileNotFoundError:
        print(f"[train_offline] {GROUND_TRUTH_CSV} not found -- no ground truth, cannot evaluate")
        return {}

    intervals_by_gpsi = {}
    for gpsi, events in events_by_gpsi.items():
        events.sort()
        intervals = []
        onset = None
        for ts, action in events:
            if action == "ON":
                onset = ts
            elif action == "OFF" and onset is not None:
                intervals.append((onset, ts))
                onset = None
        if onset is not None:
            intervals.append((onset, float("inf")))
        intervals_by_gpsi[gpsi] = intervals
    return intervals_by_gpsi


def is_anomalous(ts, intervals):
    return any(on <= ts < off for on, off in intervals)


def windows_with_labels(samples, intervals, seq_len):
    """Every sliding window across the full chronological sequence, labeled
    by whether the window's LAST sample falls inside a ground-truth
    anomalous interval -- that's the real-time-equivalent question ("is it
    anomalous right now, given the trailing window")."""
    out = []
    for i in range(len(samples) - seq_len + 1):
        chunk = samples[i:i + seq_len]
        last_ts = chunk[-1][0]
        label = 1 if is_anomalous(last_ts, intervals) else 0
        features = [[s[1], s[2]] for s in chunk]
        out.append((last_ts, features, label))
    return out


def nominal_only_windows(samples, intervals, seq_len):
    """Contiguous nominal runs only -- never slide a training window across
    an anomalous sample."""
    runs, current = [], []
    for s in samples:
        if is_anomalous(s[0], intervals):
            if current:
                runs.append(current)
                current = []
        else:
            current.append(s)
    if current:
        runs.append(current)

    out = []
    for run in runs:
        for i in range(len(run) - seq_len + 1):
            chunk = run[i:i + seq_len]
            out.append([[s[1], s[2]] for s in chunk])
    return out


CONSECUTIVE_TO_TRIGGER = 3  # must match nwdaf_analytics_emulator.py's live value


def _apply_hysteresis(errs, threshold):
    """Replays the exact NORMAL<->ANOMALOUS state machine the live service
    runs (3 consecutive samples on the wrong side before flipping), so the
    resulting prediction sequence matches what actually gets deployed
    instead of raw instantaneous thresholding."""
    preds = []
    state = "NORMAL"
    consecutive_high = consecutive_low = 0
    for e in errs:
        if e > threshold:
            consecutive_high += 1
            consecutive_low = 0
        else:
            consecutive_low += 1
            consecutive_high = 0
        if consecutive_high >= CONSECUTIVE_TO_TRIGGER and state == "NORMAL":
            state = "ANOMALOUS"
        elif consecutive_low >= CONSECUTIVE_TO_TRIGGER and state == "ANOMALOUS":
            state = "NORMAL"
        preds.append(1 if state == "ANOMALOUS" else 0)
    return preds


def _confusion(preds, labels):
    tp = sum(1 for p, l in zip(preds, labels) if p == 1 and l == 1)
    fp = sum(1 for p, l in zip(preds, labels) if p == 1 and l == 0)
    fn = sum(1 for p, l in zip(preds, labels) if p == 0 and l == 1)
    tn = sum(1 for p, l in zip(preds, labels) if p == 0 and l == 0)
    precision = tp / (tp + fp) if (tp + fp) else float("nan")
    recall = tp / (tp + fn) if (tp + fn) else float("nan")
    f1 = (2 * precision * recall / (precision + recall)
          if (precision + recall) and precision == precision and recall == recall else float("nan"))
    accuracy = (tp + tn) / len(labels) if labels else float("nan")
    return {"tp": tp, "fp": fp, "fn": fn, "tn": tn,
            "precision": precision, "recall": recall, "f1": f1, "accuracy": accuracy}


def train_and_evaluate(gpsi, samples, intervals):
    train_windows = nominal_only_windows(samples, intervals, SEQ_LEN)
    if len(train_windows) < 10:
        print(f"[train_offline] {gpsi}: only {len(train_windows)} nominal training windows, skipping")
        return None

    x = torch.tensor(train_windows, dtype=torch.float32)
    mean = x.mean(dim=(0, 1))
    std = x.std(dim=(0, 1)).clamp_min(1e-3)
    x_norm = (x - mean) / std

    model = LSTMAutoencoder()
    opt = torch.optim.Adam(model.parameters(), lr=0.01)
    loss_fn = nn.MSELoss(reduction="none")

    run_id = time.time()  # distinguishes this run from any earlier ones in the same CSV
    is_new = not os.path.exists(TRAINING_LOG_CSV)
    with open(TRAINING_LOG_CSV, "a", newline="") as f:
        w = csv.writer(f)
        if is_new:
            w.writerow(["run_id", "gpsi", "epoch", "loss"])
        for epoch in range(EPOCHS):
            opt.zero_grad()
            out = model(x_norm)
            loss = loss_fn(out, x_norm).mean()
            loss.backward()
            opt.step()
            w.writerow([run_id, gpsi, epoch, float(loss.item())])

    with torch.no_grad():
        out = model(x_norm)
        train_err = loss_fn(out, x_norm).mean(dim=(1, 2))
    threshold = float(train_err.mean() + 3 * train_err.std())

    os.makedirs(MODEL_DIR, exist_ok=True)
    torch.save({
        "state_dict": model.state_dict(),
        "mean": mean, "std": std, "threshold": threshold,
    }, f"{MODEL_DIR}/{gpsi}.pt")
    print(f"[train_offline] {gpsi}: trained on {len(train_windows)} nominal windows, "
          f"threshold={threshold:.5f}, saved to {MODEL_DIR}/{gpsi}.pt")

    eval_windows = windows_with_labels(samples, intervals, SEQ_LEN)
    t0 = eval_windows[0][0]
    xs, errs, labels = [], [], []
    with torch.no_grad():
        for ts, features, label in eval_windows:
            fx = (torch.tensor([features], dtype=torch.float32) - mean) / std
            err = float(((model(fx) - fx) ** 2).mean())
            xs.append(ts - t0)
            errs.append(err)
            labels.append(label)

    # raw: flags the instant error crosses threshold, no debounce
    raw_preds = [1 if e > threshold else 0 for e in errs]
    raw_metrics = _confusion(raw_preds, labels)

    # debounced: replays the SAME 3-consecutive-sample hysteresis the live
    # nwdaf_analytics_emulator.py actually applies -- this is the number
    # that reflects what gets deployed, not raw per-window thresholding
    debounced_preds = _apply_hysteresis(errs, threshold)
    debounced_metrics = _confusion(debounced_preds, labels)

    metrics = {"gpsi": gpsi, **{f"raw_{k}": v for k, v in raw_metrics.items()},
               **{f"debounced_{k}": v for k, v in debounced_metrics.items()}}
    print(f"[train_offline] {gpsi}: RAW       TP={raw_metrics['tp']} FP={raw_metrics['fp']} "
          f"FN={raw_metrics['fn']} TN={raw_metrics['tn']} | precision={raw_metrics['precision']:.3f} "
          f"recall={raw_metrics['recall']:.3f} f1={raw_metrics['f1']:.3f}")
    print(f"[train_offline] {gpsi}: DEBOUNCED TP={debounced_metrics['tp']} FP={debounced_metrics['fp']} "
          f"FN={debounced_metrics['fn']} TN={debounced_metrics['tn']} | precision={debounced_metrics['precision']:.3f} "
          f"recall={debounced_metrics['recall']:.3f} f1={debounced_metrics['f1']:.3f} "
          f"(<- this one matches live deployment behavior)")

    _log_metrics(metrics, run_id)
    _plot_training(gpsi, run_id)
    _plot_evaluation(gpsi, xs, errs, labels, threshold, metrics)
    return metrics, (xs, errs, labels, threshold)


def _log_metrics(m, run_id):
    is_new = not os.path.exists(METRICS_CSV)
    cols = ["run_id", "gpsi", "raw_tp", "raw_fp", "raw_fn", "raw_tn", "raw_precision", "raw_recall", "raw_f1", "raw_accuracy",
            "debounced_tp", "debounced_fp", "debounced_fn", "debounced_tn",
            "debounced_precision", "debounced_recall", "debounced_f1", "debounced_accuracy"]
    with open(METRICS_CSV, "a", newline="") as f:
        w = csv.writer(f)
        if is_new:
            w.writerow(cols)
        w.writerow([run_id] + [m[c] for c in cols if c != "run_id"])


def _plot_training(gpsi, run_id):
    """Only ever plots the CURRENT run's curve -- run_id makes re-running
    the script safe even if old rows from an earlier (e.g. buggy-data) run
    are still sitting in the CSV."""
    epochs, losses = [], []
    with open(TRAINING_LOG_CSV) as f:
        for row in csv.DictReader(f):
            if row["gpsi"] != gpsi or float(row["run_id"]) != run_id:
                continue
            epochs.append(int(row["epoch"]))
            losses.append(float(row["loss"]))
    epochs, losses = zip(*sorted(zip(epochs, losses)))

    fig, ax = plt.subplots(figsize=(6, 4))
    ax.plot(epochs, losses, linewidth=2, color=COLOR_LOSS)
    ax.set_yscale("log")
    ax.set_xlabel("Epoch")
    ax.set_ylabel("Training loss (MSE, log scale)")
    ax.set_title(f"{gpsi} — Autoencoder Training Convergence", fontweight="bold")
    fig.tight_layout()
    fig.savefig(f"fig_offline_training_{gpsi}.png")
    plt.close(fig)
    print(f"[train_offline] wrote fig_offline_training_{gpsi}.png")


def _shade_anomalous_spans(ax, xs, labels, color=COLOR_ANOMALY_SPAN, alpha=0.25):
    in_span, span_start = False, None
    for x, l in zip(xs, labels):
        if l == 1 and not in_span:
            in_span, span_start = True, x
        elif l == 0 and in_span:
            ax.axvspan(span_start, x, color=color, alpha=alpha, zorder=1)
            in_span = False
    if in_span:
        ax.axvspan(span_start, xs[-1], color=color, alpha=alpha, zorder=1)


def _plot_evaluation(gpsi, xs, errs, labels, threshold, metrics):
    fig, ax = plt.subplots(figsize=(11, 4.5))
    ax.plot(xs, errs, color=COLOR_ERROR, linewidth=1.1, label="Reconstruction error", zorder=3)
    ax.axhline(threshold, color=COLOR_THRESHOLD, linestyle="--", linewidth=1.3,
               label=f"Threshold ({threshold:.3f})", zorder=3)
    ax.set_yscale("log")  # <- the fix: without this, the anomaly spike (~1e5) crushes
                          #    every smaller false-positive fluctuation flat to zero
    _shade_anomalous_spans(ax, xs, labels)

    ax.set_xlabel("Time (s)")
    ax.set_ylabel("Reconstruction error (log scale)")
    ax.set_title(f"{gpsi} — Detection vs. Ground Truth", fontweight="bold")
    ax.text(0.01, 0.02,
            f"Debounced (live-equivalent): P={metrics['debounced_precision']:.2f}  "
            f"R={metrics['debounced_recall']:.2f}  F1={metrics['debounced_f1']:.2f}  "
            f"Acc={metrics['debounced_accuracy']:.3f}",
            transform=ax.transAxes, fontsize=9, va="bottom",
            bbox=dict(boxstyle="round", facecolor="white", alpha=0.85, edgecolor="#cccccc"))
    ax.legend(loc="upper right", framealpha=0.9)
    fig.tight_layout()
    fig.savefig(f"fig_offline_eval_{gpsi}.png")
    plt.close(fig)
    print(f"[train_offline] wrote fig_offline_eval_{gpsi}.png")


def plot_all_shuttles(eval_data_by_gpsi):
    """One combined figure, one subplot per shuttle, sharing an x-axis and
    consistent styling -- this is the paper figure, not the 5 separate ones."""
    gpsis = sorted(eval_data_by_gpsi.keys())
    n = len(gpsis)
    fig, axes = plt.subplots(n, 1, figsize=(11, 2.3 * n), sharex=False)
    if n == 1:
        axes = [axes]

    for ax, gpsi in zip(axes, gpsis):
        xs, errs, labels, threshold = eval_data_by_gpsi[gpsi]
        ax.plot(xs, errs, color=COLOR_ERROR, linewidth=1.0, label="Reconstruction error")
        ax.axhline(threshold, color=COLOR_THRESHOLD, linestyle="--", linewidth=1.1, label="Threshold")
        ax.set_yscale("log")
        _shade_anomalous_spans(ax, xs, labels)
        ax.set_ylabel(gpsi, fontsize=10, fontweight="bold", rotation=0, ha="right", va="center")
        ax.tick_params(labelsize=8)

    axes[-1].set_xlabel("Time (s)")
    handles, labels_ = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels_, loc="upper center", ncol=3, bbox_to_anchor=(0.5, 1.02), framealpha=0.9)
    fig.suptitle("Fleet-wide Anomaly Detection: Reconstruction Error vs. Ground Truth", y=1.05, fontweight="bold")
    fig.tight_layout()
    fig.savefig("fig_offline_eval_ALL.png", bbox_inches="tight")
    plt.close(fig)
    print("[train_offline] wrote fig_offline_eval_ALL.png")


def plot_metrics_summary(all_metrics):
    """One bar chart: precision/recall/F1/accuracy per shuttle, debounced
    (live-equivalent) numbers -- the compact 'how good is the model' figure."""
    gpsis = [m["gpsi"] for m in all_metrics]
    metric_keys = ["debounced_precision", "debounced_recall", "debounced_f1", "debounced_accuracy"]
    metric_labels = ["Precision", "Recall", "F1", "Accuracy"]
    colors = ["#1f4e8c", "#2f855a", "#805ad5", "#dd6b20"]

    x = range(len(gpsis))
    width = 0.2
    fig, ax = plt.subplots(figsize=(9, 4.5))
    for i, (key, label, color) in enumerate(zip(metric_keys, metric_labels, colors)):
        offsets = [xi + (i - 1.5) * width for xi in x]
        values = [m[key] for m in all_metrics]
        ax.bar(offsets, values, width=width, label=label, color=color)

    ax.set_xticks(list(x))
    ax.set_xticklabels(gpsis)
    ax.set_ylim(0, 1.05)
    ax.set_ylabel("Score")
    ax.set_title("LSTM Anomaly Detector — Performance per Shuttle (debounced, live-equivalent)", fontweight="bold")
    ax.legend(loc="lower right", ncol=4, framealpha=0.9)
    fig.tight_layout()
    fig.savefig("fig_offline_metrics_summary.png")
    plt.close(fig)
    print("[train_offline] wrote fig_offline_metrics_summary.png")


def main():
    telemetry = load_telemetry()
    ground_truth = load_ground_truth()
    if not ground_truth:
        return

    targets = sys.argv[1:] or sorted(telemetry.keys())
    all_metrics = []
    eval_data_by_gpsi = {}
    for gpsi in targets:
        if gpsi not in telemetry:
            print(f"[train_offline] no telemetry for {gpsi}, skipping")
            continue
        result = train_and_evaluate(gpsi, telemetry[gpsi], ground_truth.get(gpsi, []))
        if result:
            m, curve_data = result
            all_metrics.append(m)
            eval_data_by_gpsi[gpsi] = curve_data

    if all_metrics:
        print("\n=== summary across all shuttles (debounced, live-equivalent) ===")
        for m in all_metrics:
            print(f"{m['gpsi']:12s} precision={m['debounced_precision']:.3f} recall={m['debounced_recall']:.3f} "
                  f"f1={m['debounced_f1']:.3f} accuracy={m['debounced_accuracy']:.3f}")

    if len(eval_data_by_gpsi) > 1:
        plot_all_shuttles(eval_data_by_gpsi)
    if len(all_metrics) > 1:
        plot_metrics_summary(all_metrics)


if __name__ == "__main__":
    main()
