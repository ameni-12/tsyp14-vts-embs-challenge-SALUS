"""CAN identifiers, enumerations and timing constants shared by every component.

This module is the single source of truth for values that two processes must agree on.
"""

from enum import IntEnum


class CanId(IntEnum):
    MRM_REQUEST = 0x0F0  # DMS -> ECU, on an event
    MRM_ACK = 0x0F1  # ECU -> DMS, 10 Hz during an event
    ADAS_NONCE = 0x0F3  # ECU -> DMS, classic CAN profile only
    DMS_STATUS = 0x1A0  # DMS -> ECU, every 100 ms (heartbeat)
    EMERGENCY_INFO = 0x1A1  # DMS -> emergency centre, sealed, never forwarded to chassis
    VEH_STATE = 0x2A0  # gateway -> DMS, mirrored speed / steering / pedals


class SystemState(IntEnum):
    MONITORING = 0
    SUSPECT = 1
    ALERT = 2
    VERIFICATION = 3
    MRM_REQUESTED = 4
    DECELERATING = 5
    STOPPED = 6
    DEGRADED = 7
    OVERRIDE = 8


class Family(IntEnum):
    """Sensor families. The value is the bit position in the status frame's health flags."""

    CARDIAC = 0
    MOTION = 1
    VEHICLE = 2
    RESPONSIVENESS = 3


class RequestType(IntEnum):
    NONE = 0
    MRM_STOP = 1


class AckStatus(IntEnum):
    IDLE = 0
    NONCE_ISSUED = 1
    ACCEPTED = 2
    REJECTED = 3
    DISTRUSTED = 4


class ReasonCode(IntEnum):
    OK = 0
    BAD_TAG = 1
    STALE = 2
    BAD_PERMIT = 3
    NONCE_EXPIRED = 4
    SEQUENCE_NOT_OBSERVED = 5
    DRIVER_INPUT = 6
    DECEL_LIMIT = 7
    DISTRUSTED = 8
    DMS_LOST = 9


class MrmStatus(IntEnum):
    NONE = 0
    DECELERATING = 1
    STOPPED = 2
    CANCELLED = 3


class EventClass(IntEnum):
    """Layer B result. Travels only inside the sealed emergency info, never in clear frames."""

    C0_NORMAL = 0
    C1_CARDIAC = 1
    C2_SEIZURE = 2
    C3_UNCERTAIN = 3


class VehFlag(IntEnum):
    """Bit positions in VehState.flags."""

    CANCEL_PRESSED = 0
    HAZARDS_ON = 1
    DOORS_UNLOCKED = 2


# Timing (seconds unless stated). Design values from the link architecture document.
TICK_S = 0.5
SUSPECT_TICKS = 2
ALERT_S = 1.5
VERIFICATION_S = 2.5
STATUS_PERIOD_S = 0.1
STATUS_TIMEOUT_S = 0.3
ACK_PERIOD_S = 0.1
VEH_STATE_PERIOD_S = 0.05
VEH_STATE_TIMEOUT_S = 0.5
NONCE_LIFETIME_S = 4.0

# Safety limits.
DECEL_CAP_DMS2 = 25  # 2.5 m/s^2 in units of 0.1 m/s^2
MAX_FAILURES = 3
FAILURE_WINDOW_S = 60.0

# Fusion thresholds from the Phase 1 paper.
LAYER_A_THRESHOLD = 0.45
FAMILY_THRESHOLD = 0.60
MIN_FAMILIES = 2

# Emergency centre contract: the gateway POSTs JSON {"blob_b64": "<base64 of the sealed bytes>"}.
PSAP_PATH = "/api/emergency"
SEALED_LEN = 48
