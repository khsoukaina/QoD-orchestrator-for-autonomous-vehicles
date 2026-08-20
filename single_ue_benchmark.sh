#!/usr/bin/env bash
# single_ue_benchmark.sh -- isolated, single-shuttle A/B/C benchmark. No
# fleet contention (only shuttle-1 runs) -- this deliberately removes every
# fairness/reallocation confound so the ONLY thing being measured is: how
# much sooner does shuttle-1 actually get prioritized, relative to the real
# GPS-loss onset, under each condition:
#
#   no-qod      AF/PCF never intervene at all -- pure floor baseline
#   reactive    AF requests QoD only once GPS loss is CONFIRMED
#               (REACTIVE_CONFIRM_DELAY_S after the real onset -- see
#               shuttle_app.py for why this delay matters)
#   predictive  AF requests QoD from the trained model's threshold-crossing,
#               ahead of confirmation -- this project's actual contribution
#
# This script restarts the enforcer with DEFAULT_CEIL_MBPS_OVERRIDE set (no
# competing traffic here, so an artificial ceiling gap is needed to see any
# throughput difference at all), then restores it to normal/fleet capacity
# on exit (via trap, even if the script fails partway) -- you never need to
# remember to toggle this back yourself.
#
# PREREQUISITES (not started by this script):
#   - setup_control_plane.sh already run (ns_cp exists)
#   - nef_service.py, pcf_service.py, nwdaf_analytics_emulator.py (with
#     PRETRAINED_MODEL_DIR set -- shuttle-1's model must already be
#     trained, see train_offline.py), af_xr_service.py already running
#   - smf_upf_enforcer.py already running (this script restarts it itself)
#   - sink.py running on upfgtp
#   - af_shuttle_emergency.py is NOT required to be running beforehand --
#     this script starts/stops it itself per condition
#
# Usage:
#   export SINK_HOST=10.60.100.2   # or whatever your sink's real address is
#   sudo -E bash single_ue_benchmark.sh
set -e
cd ~/qod_core

if [ -z "$SINK_HOST" ]; then
  echo "SINK_HOST not set -- export it before running (see prerequisites above)"
  exit 1
fi

echo "=== Restarting enforcer with DEFAULT_CEIL_MBPS_OVERRIDE=5 (single-UE isolation) ==="
sudo pkill -f smf_upf_enforcer.py
sleep 1
sudo env DEFAULT_CEIL_MBPS_OVERRIDE=5 python3 -u smf_upf_enforcer.py > logs/enforcer.log 2>&1 &
sleep 2

restore_enforcer() {
    echo ""
    echo "=== Restoring enforcer to normal (fleet) capacity -- no override ==="
    sudo pkill -f smf_upf_enforcer.py
    sleep 1
    sudo python3 -u smf_upf_enforcer.py > logs/enforcer.log 2>&1 &
    sleep 2
}
trap restore_enforcer EXIT

run_condition() {
    local mode=$1
    echo ""
    echo "=== [$mode] starting ==="

    sudo pkill -f "af_shuttle_emergency.py" 2>/dev/null || true
    sudo pkill -f "SHUTTLE_ID=shuttle-1" 2>/dev/null || true
    sleep 2
    rm -f throughput_log.csv af_events.csv injection_log.csv

    local trigger_mode="reactive"
    if [ "$mode" = "predictive" ]; then
        trigger_mode="predictive"
    fi

    if [ "$mode" != "no-qod" ]; then
        sudo ip netns exec ns_cp env TRIGGER_MODE=$trigger_mode python3 -u af_shuttle_emergency.py \
            > logs/bench_af_${mode}.log 2>&1 &
        sleep 3
        if [ "$mode" = "predictive" ]; then
            grep "loaded PRE-TRAINED" logs/nwdaf.log | tail -1 || \
                echo "WARNING: shuttle-1's pretrained model doesn't appear loaded -- predictive condition may be invalid"
        fi
    fi

    sudo SHUTTLE_ID=shuttle-1 PORT=9001 SINK_HOST=$SINK_HOST TRIGGER_MODE=$trigger_mode \
        python3 -u shuttle_app.py > logs/bench_shuttle_${mode}.log 2>&1 &
    echo "[$mode] settling baseline for 15s..."
    sleep 15

    echo "[$mode] injecting GPS loss..."
    python3 inject_gps_loss.py shuttle-1 on
    sleep 20
    python3 inject_gps_loss.py shuttle-1 off
    echo "[$mode] recovery window..."
    sleep 12

    cp throughput_log.csv bench_${mode}_throughput.csv 2>/dev/null || echo "WARNING: no throughput_log.csv for $mode"
    cp af_events.csv bench_${mode}_af_events.csv 2>/dev/null || echo "[$mode] no af_events.csv (expected for no-qod)"
    cp injection_log.csv bench_${mode}_injection.csv 2>/dev/null || echo "WARNING: no injection_log.csv for $mode"

    sudo pkill -f "af_shuttle_emergency.py" 2>/dev/null || true
    sudo pkill -f "SHUTTLE_ID=shuttle-1" 2>/dev/null || true
    sleep 2
    echo "=== [$mode] done ==="
}

run_condition "no-qod"
run_condition "reactive"
run_condition "predictive"

echo ""
echo "=== All three conditions captured. Plotting comparison. ==="
python3 plot_single_ue_benchmark.py
