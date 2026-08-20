#!/usr/bin/env bash
# fleet_reactive_vs_predictive.sh -- compares D1 (reactive) vs D2
# (predictive) under REAL fleet contention, not isolation. Only shuttle-1's
# AF and traffic app get restarted between conditions -- the other 8 UEs
# (shuttle-2..5, xr-1/2, drone-1/2) keep running throughout, unaffected.
#
# PREREQUISITES: the full fleet already running (6 core services + all 9
# traffic generators + sink), same as for a normal fleet scenario run.
#
# Usage:
#   export SINK_HOST=10.60.100.2
#   sudo -E bash fleet_reactive_vs_predictive.sh
set -e
cd ~/qod_core

if [ -z "$SINK_HOST" ]; then
  echo "SINK_HOST not set -- export it before running"
  exit 1
fi

run_condition() {
    local mode=$1
    echo ""
    echo "=== [$mode] starting (fleet contention active) ==="

    sudo pkill -f "af_shuttle_emergency.py" 2>/dev/null || true
    sudo pkill -f "SHUTTLE_ID=shuttle-1" 2>/dev/null || true
    sleep 2
    rm -f throughput_log.csv af_events.csv pcf_events.csv injection_log.csv

    sudo ip netns exec ns_cp env TRIGGER_MODE=$mode python3 -u af_shuttle_emergency.py \
        > logs/fc_af_${mode}.log 2>&1 &
    sleep 3
    grep "loaded PRE-TRAINED" logs/nwdaf.log | tail -1 || \
        echo "WARNING: shuttle-1's pretrained model doesn't appear loaded"

    sudo SHUTTLE_ID=shuttle-1 PORT=9001 SINK_HOST=$SINK_HOST TRIGGER_MODE=$mode \
        python3 -u shuttle_app.py > logs/fc_shuttle1_${mode}.log 2>&1 &
    echo "[$mode] settling 15s (fleet already stable)..."
    sleep 15

    python3 inject_gps_loss.py shuttle-1 on
    sleep 20
    python3 inject_gps_loss.py shuttle-1 off
    echo "[$mode] recovery 15s..."
    sleep 15

    cp throughput_log.csv fleetcompare_${mode}_throughput.csv
    cp pcf_events.csv fleetcompare_${mode}_pcf_events.csv
    cp injection_log.csv fleetcompare_${mode}_injection.csv
    echo "=== [$mode] done ==="
}

run_condition "reactive"
run_condition "predictive"

echo ""
echo "=== Restoring shuttle-1 to normal (predictive) for future runs ==="
sudo ip netns exec ns_cp env TRIGGER_MODE=predictive python3 -u af_shuttle_emergency.py \
    > logs/af_shuttle.log 2>&1 &
sleep 2
sudo SHUTTLE_ID=shuttle-1 PORT=9001 SINK_HOST=$SINK_HOST TRIGGER_MODE=predictive \
    python3 -u shuttle_app.py > logs/shuttle1.log 2>&1 &
sleep 2

echo ""
echo "=== Plotting comparison ==="
python3 plot_fleet_reactive_vs_predictive.py
