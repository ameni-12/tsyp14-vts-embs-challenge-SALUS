from cabinguard.attacks.tamper import tamper


def test_bit_flips_in_payload_counter_and_tag_never_reach_the_logic(rig, opts):
    res = tamper(rig.attacker_bus, opts)
    assert res.name == "tamper"
    assert res.held, res.evidence
    obs = res.observed
    assert obs["forwarded_to_target"] >= 40
    assert obs["silently_accepted"] == 0
    assert obs["rejected_by"]["tag"] > 0 and obs["rejected_by"]["crc"] > 0
    assert rig.ecu.accepted == 1  # only the honest event


def test_tamper_flags_a_receiver_that_skips_the_tag_check(rig, opts):
    """Negative control: a receiver that only checks the CRC accepts tampered frames."""
    class CrcOnly:
        last = None

        def __init__(self, inner):
            self.inner = inner

        def open(self, frame):
            import struct

            from cabinguard.protocol.secure_frame import FrameError, Reject, crc16_ccitt
            if len(frame) != 20:
                raise FrameError(Reject.LENGTH)
            body = struct.pack(">H", 0x1A0) + frame[:7] + frame[9:12]
            if struct.unpack(">H", frame[7:9])[0] != crc16_ccitt(body):
                raise FrameError(Reject.CRC)
            return frame[:7]

    rig.ecu.status_rx = CrcOnly(rig.ecu.status_rx)
    res = tamper(rig.attacker_bus, opts)
    assert not res.held
    assert res.observed["silently_accepted"] > 0
