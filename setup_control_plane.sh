#!/usr/bin/env bash
# setup_control_plane.sh
#
# Creates ns_cp, the dedicated network namespace that hosts NEF/PCF/NWDAF-
# emulator/AFs, isolated from the UPF's user-plane traffic on upfgtp. This is
# what fixed the SYN-ACK-delayed-by-UDP-flood problem: control-plane sockets
# no longer share a backlog/queue with the LIDAR data plane.
#
# The UPF enforcer stays OUTSIDE this namespace (root ns) since upfgtp only
# exists there -- see smf_upf_enforcer.py.
set -euo pipefail

NS=ns_cp
VETH_HOST=veth_cp_host
VETH_NS=veth_cp_ns
HOST_IP=192.168.50.1
NS_IP=192.168.50.2
PREFIX=30

if ip netns list | grep -qw "$NS"; then
  echo "[setup_control_plane] $NS already exists, tearing down first"
  ip netns delete "$NS" || true
  ip link delete "$VETH_HOST" 2>/dev/null || true
fi

echo "[setup_control_plane] creating namespace $NS"
ip netns add "$NS"

echo "[setup_control_plane] creating veth pair $VETH_HOST <-> $VETH_NS"
ip link add "$VETH_HOST" type veth peer name "$VETH_NS"
ip link set "$VETH_NS" netns "$NS"

ip addr add "${HOST_IP}/${PREFIX}" dev "$VETH_HOST"
ip link set "$VETH_HOST" up

ip netns exec "$NS" ip addr add "${NS_IP}/${PREFIX}" dev "$VETH_NS"
ip netns exec "$NS" ip link set "$VETH_NS" up
ip netns exec "$NS" ip link set lo up

echo "[setup_control_plane] verifying reachability"
ping -c1 -W1 "$NS_IP" >/dev/null && echo "  host -> ns_cp: OK" || { echo "  host -> ns_cp: FAILED"; exit 1; }
ip netns exec "$NS" ping -c1 -W1 "$HOST_IP" >/dev/null && echo "  ns_cp -> host: OK" || { echo "  ns_cp -> host: FAILED"; exit 1; }

echo "[setup_control_plane] done. Run NEF/PCF/NWDAF/AF services with:"
echo "  ip netns exec $NS python3 nef_service.py"
echo "(the UPF enforcer runs unnamespaced, in the root ns)"
