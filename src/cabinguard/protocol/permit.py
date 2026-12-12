"""The one-use stop permit: proof that the DMS saw the nonce the ECU just issued.

permit = first 4 bytes of AES-CMAC(key, "permit" | nonce | request type | decel limit | inhibit)
"""

import hmac
import struct

from cabinguard.protocol.ids import RequestType
from cabinguard.protocol.secure_frame import aes_cmac

_LABEL = b"permit"


def derive_permit(key: bytes, *, nonce: int, request_type: RequestType, decel_limit_dms2: int,
                  accel_inhibit: bool) -> int:
    if not 0 <= nonce <= 0xFFFFFFFF:
        raise ValueError("nonce must fit in 32 bits")
    if not 0 <= decel_limit_dms2 <= 0xFF:
        raise ValueError("decel_limit_dms2 must fit in one byte")
    message = _LABEL + struct.pack(">IBBB", nonce, int(request_type), decel_limit_dms2, int(accel_inhibit))
    return int.from_bytes(aes_cmac(key, message)[:4], "big")


def check_permit(key: bytes, permit: int, *, nonce: int, request_type: RequestType,
                 decel_limit_dms2: int, accel_inhibit: bool) -> bool:
    if not 0 <= permit <= 0xFFFFFFFF:
        return False
    expected = derive_permit(key, nonce=nonce, request_type=request_type,
                             decel_limit_dms2=decel_limit_dms2, accel_inhibit=accel_inhibit)
    return hmac.compare_digest(expected.to_bytes(4, "big"), permit.to_bytes(4, "big"))
