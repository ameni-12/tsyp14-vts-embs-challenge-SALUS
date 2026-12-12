#!/usr/bin/env bash
# Create the two virtual CAN segments CabinGuard uses on the socketcan backend:
#   vcan0  DMS <-> gateway          vcan1  gateway <-> ECU, vehicle model, ICSim
# Both carry 20-byte secured frames (and vcan0 the 48-byte sealed report), so both get the
# CAN-FD MTU. Run once per boot, with root rights:
#   sudo scripts/setup_vcan.sh          create (safe to run again)
#   sudo scripts/setup_vcan.sh down     remove
set -euo pipefail

readonly DEVICES=(vcan0 vcan1)
readonly CANFD_MTU=72

if [[ ${1:-up} != up && ${1:-up} != down ]]; then
    echo "usage: sudo $0 [up|down]" >&2
    exit 2
fi
if [[ $EUID -ne 0 ]]; then
    echo "this script changes network interfaces: run it with sudo" >&2
    exit 1
fi

if [[ ${1:-up} == down ]]; then
    for dev in "${DEVICES[@]}"; do
        if ip link show "$dev" >/dev/null 2>&1; then
            ip link delete "$dev"
            echo "removed $dev"
        fi
    done
    exit 0
fi

modprobe vcan
for dev in "${DEVICES[@]}"; do
    if ! ip link show "$dev" >/dev/null 2>&1; then
        ip link add dev "$dev" type vcan
    fi
    ip link set "$dev" down  # the MTU can only change while the interface is down
    ip link set "$dev" mtu "$CANFD_MTU"
    ip link set "$dev" up
    echo "$dev up, mtu $(cat "/sys/class/net/$dev/mtu")"
done
echo "done: CabinGuard now picks the socketcan backend (or set CABINGUARD_BUS=socketcan)"
