"""Regression tests for the protocol review findings F1 to F5 (all fixed in the protocol layer)."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from cabinguard.protocol import keys
from cabinguard.protocol.ids import CanId, RequestType
from cabinguard.protocol.permit import check_permit, derive_permit
from cabinguard.protocol.secure_frame import (
    FrameError,
    Receiver,
    Reject,
    Sender,
    resume_after,
)

KEY = bytes(range(16))
PAYLOAD = bytes(range(7))


def test_f1_fresh_receiver_accepts_sender_on_trip_300():
    frame = Sender(KEY, CanId.DMS_STATUS, trip=300).seal(PAYLOAD)
    assert Receiver(KEY, CanId.DMS_STATUS).open(frame) == PAYLOAD


def test_f2_receiver_restarted_from_its_persisted_trip_rejects_every_recorded_frame(tmp_path):
    old_trip = Sender(KEY, CanId.DMS_STATUS, trip=1).seal(PAYLOAD)
    tx = Sender(KEY, CanId.DMS_STATUS, trip=2)
    recorded = [tx.seal(PAYLOAD) for _ in range(3)]
    live = Receiver(KEY, CanId.DMS_STATUS,
                    on_new_trip=lambda trip: keys.save_rx_trip("ecu-status", trip, tmp_path))
    for frame in recorded:
        live.open(frame)

    restarted = Receiver(KEY, CanId.DMS_STATUS,
                         last=resume_after(keys.load_rx_trip("ecu-status", tmp_path)))
    for frame in [old_trip, *recorded]:
        with pytest.raises(FrameError) as err:
            restarted.open(frame)
        assert err.value.reason is Reject.STALE
    assert restarted.open(Sender(KEY, CanId.DMS_STATUS, trip=3).seal(PAYLOAD)) == PAYLOAD


def test_f3_link_recovers_after_a_gap_of_5000_lost_frames():
    tx, rx = Sender(KEY, CanId.DMS_STATUS, trip=1), Receiver(KEY, CanId.DMS_STATUS)
    rx.open(tx.seal(PAYLOAD))
    for _ in range(5000):  # frames the attacker jammed or the bus lost
        tx.seal(PAYLOAD)
    assert rx.open(tx.seal(PAYLOAD)) == PAYLOAD


def test_f4_concurrent_first_start_sees_the_same_key(tmp_path, monkeypatch):
    path = tmp_path / "k.key"
    seen = {}
    real = keys.secrets.token_bytes

    def interleave(n):
        if "b" not in seen:  # "process B" starts while A is still making its key
            seen["b"] = None
            seen["b"] = keys.load_or_create_key(path, length=16)
        return real(n)

    monkeypatch.setattr(keys.secrets, "token_bytes", interleave)
    key_a = keys.load_or_create_key(path, length=16)
    assert seen["b"] == key_a
    assert keys.load_or_create_key(path, length=16) == key_a


def test_f5_check_permit_rejects_out_of_range_permit():
    args = {"nonce": 7, "request_type": RequestType.MRM_STOP, "decel_limit_dms2": 20, "accel_inhibit": True}
    good = derive_permit(KEY, **args)
    assert check_permit(KEY, good, **args)
    assert not check_permit(KEY, good + 2**32, **args)
    assert not check_permit(KEY, good - 2**32, **args)


def test_f11_concurrent_senders_never_share_a_trip(tmp_path):
    with ThreadPoolExecutor(max_workers=8) as pool:
        trips = list(pool.map(lambda _: keys.next_trip("dms", tmp_path), range(40)))
    assert sorted(trips) == list(range(1, 41))
