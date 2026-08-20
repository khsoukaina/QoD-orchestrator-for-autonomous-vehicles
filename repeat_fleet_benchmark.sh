#!/usr/bin/env bash
# repeat_fleet_benchmark.sh -- runs N repetitions of the full fleet scenario
# (shuttle-1 GPS loss, all 9 UEs already running) to get real reproducibility
# statistics instead of a single sample. Assumes the fleet (all core
# services + traffic generators) is ALREADY running -- this script only
# handles the repeated inject/measure/save cycle.
#
# For each repetition: clears the per-run CSVs, injects, waits, releases,
# waits, then extracts key metrics (ADMIT delay, shuttle-1 peak throughput,
# XR compression, PCF chain latency) into repeat_summary.csv, and saves the
# raw per-run throughput/injection CSVs for the spaghetti-plot overlay.
#
# Usage:
#   sudo -E bash repeat_fleet_benchmark.sh 10
set -e
cd ~/qod_core
N=${1:-10}

echo "run_id,admit_delay_s,shuttle1_baseline_mbps,shuttle1_peak_mbps,xr1_baseline_mbps,xr1_during_mbps,chain_ms" > repeat_summary.csv

for i in $(seq 1 $N); do
    echo ""
    echo "=== Repetition $i / $N ==="
    rm -f throughput_log.csv af_events.csv pcf_events.csv injection_log.csv

    echo "[$i] settling 15s..."
    sleep 15
    python3 inject_gps_loss.py shuttle-1 on
    sleep 20
    python3 inject_gps_loss.py shuttle-1 off
    echo "[$i] recovery 15s..."
    sleep 15

    cp throughput_log.csv repeat_run${i}_throughput.csv 2>/dev/null || echo "WARNING: no throughput_log.csv for run $i"
    cp injection_log.csv repeat_run${i}_injection.csv 2>/dev/null || echo "WARNING: no injection_log.csv for run $i"

    python3 extract_run_metrics.py $i >> repeat_summary.csv
    echo "[$i] $(tail -1 repeat_summary.csv)"
done

echo ""
echo "=== All $N repetitions done. Plotting summary. ==="
python3 plot_repeat_summary.py
