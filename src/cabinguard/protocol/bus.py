"""Opening the two CAN segments on whichever backend the machine offers.

CABINGUARD_BUS selects the backend:
  socketcan  Linux vcan0 / vcan1 (needs `sudo modprobe vcan` once); works with can-utils and ICSim
  udp        python-can UDP multicast; no root needed, crosses processes on one machine
  virtual    in-process only; used by unit tests
Unset: socketcan when vcan0 exists, otherwise udp.
"""

import os
from enum import Enum
from pathlib import Path

import can


class Segment(Enum):
    DMS = "dms"  # DMS <-> gateway (trust boundary TB2)
    CHASSIS = "chassis"  # gateway <-> ECU, vehicle model, ICSim (TB3)


_SOCKETCAN = {Segment.DMS: "vcan0", Segment.CHASSIS: "vcan1"}
# One port per segment: Linux delivers every joined group to all sockets bound to the same port.
_UDP = {Segment.DMS: ("239.74.163.2", 43113), Segment.CHASSIS: ("239.74.163.3", 43114)}
_FD_LENGTHS = frozenset({12, 16, 20, 24, 32, 48, 64})


def backend() -> str:
    chosen = os.environ.get("CABINGUARD_BUS")
    if chosen:
        return chosen
    return "socketcan" if Path("/sys/class/net/vcan0").exists() else "udp"


def open_bus(segment: Segment, *, receive_own_messages: bool = False) -> can.BusABC:
    kind = backend()
    if kind == "socketcan":
        return can.Bus(interface="socketcan", channel=_SOCKETCAN[segment], fd=True,
                       receive_own_messages=receive_own_messages)
    if kind == "udp":
        group, port = _UDP[segment]
        # hop_limit 0 keeps the simulated bus on this machine: frames never reach the LAN.
        return can.Bus(interface="udp_multicast", channel=group, port=port, fd=True, hop_limit=0,
                       receive_own_messages=receive_own_messages)
    if kind == "virtual":
        return can.Bus(interface="virtual", channel=f"cabinguard-{segment.value}",
                       receive_own_messages=receive_own_messages, protocol=can.CanProtocol.CAN_FD)
    raise ValueError(f"unknown CABINGUARD_BUS backend: {kind!r}")


def to_message(can_id: int, data: bytes) -> can.Message:
    """Build a frame: classic CAN up to 8 bytes, CAN-FD for the valid longer sizes."""
    if len(data) > 8 and len(data) not in _FD_LENGTHS:
        raise ValueError(f"{len(data)} bytes is not a valid CAN-FD frame length")
    return can.Message(arbitration_id=int(can_id), data=data, is_extended_id=False,
                       is_fd=len(data) > 8, check=True)


def is_plain_data_frame(msg: can.Message) -> bool:
    """True for an ordinary 11-bit data frame. Receivers drop everything else on protected IDs."""
    return not (msg.is_extended_id or msg.is_remote_frame or msg.is_error_frame)
