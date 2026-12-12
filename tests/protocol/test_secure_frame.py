import pytest
from hypothesis import given
from hypothesis import strategies as st

from cabinguard.protocol.ids import CanId
from cabinguard.protocol.secure_frame import (
    FRAME_LEN,
    FrameError,
    Freshness,
    Receiver,
    Reject,
    Sender,
    aes_cmac,
    resume_after,
)

KEY = bytes(range(16))
PAYLOAD = bytes([1, 2, 3, 4, 5, 6, 7])


def pair(trip=1, can_id=CanId.DMS_STATUS, **kw):
    return Sender(KEY, can_id, trip=trip), Receiver(KEY, can_id, **kw)


def test_aes_cmac_matches_rfc4493_empty_message_vector():
    key = bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c")
    assert aes_cmac(key, b"").hex() == "bb1d6929e95937287fa37d129b756746"


def test_sealed_frame_is_twenty_bytes_and_opens_to_the_payload():
    tx, rx = pair()
    frame = tx.seal(PAYLOAD)
    assert len(frame) == FRAME_LEN
    assert rx.open(frame) == PAYLOAD


def test_replayed_frame_is_rejected_as_stale():
    tx, rx = pair()
    frame = tx.seal(PAYLOAD)
    rx.open(frame)
    with pytest.raises(FrameError) as err:
        rx.open(frame)
    assert err.value.reason is Reject.STALE


def test_older_frame_after_newer_is_rejected_as_stale():
    tx, rx = pair()
    first, second = tx.seal(PAYLOAD), tx.seal(PAYLOAD)
    rx.open(second)
    with pytest.raises(FrameError) as err:
        rx.open(first)
    assert err.value.reason is Reject.STALE


def test_frame_sealed_with_another_key_is_rejected_as_bad_tag():
    tx = Sender(bytes(16), CanId.DMS_STATUS, trip=1)
    rx = Receiver(KEY, CanId.DMS_STATUS)
    with pytest.raises(FrameError) as err:
        rx.open(tx.seal(PAYLOAD))
    assert err.value.reason is Reject.TAG


def test_frame_moved_to_another_can_id_is_rejected():
    tx = Sender(KEY, CanId.DMS_STATUS, trip=1)
    rx = Receiver(KEY, CanId.MRM_REQUEST)
    with pytest.raises(FrameError):
        rx.open(tx.seal(PAYLOAD))


def test_wrong_length_is_rejected():
    _, rx = pair()
    with pytest.raises(FrameError) as err:
        rx.open(b"\x00" * 8)
    assert err.value.reason is Reject.LENGTH


def test_payload_must_be_seven_bytes():
    tx, _ = pair()
    with pytest.raises(ValueError):
        tx.seal(b"\x00" * 8)


def test_frame_from_a_new_trip_is_accepted_and_the_old_trip_is_then_rejected():
    old_tx, rx = pair(trip=1)
    old_frame = old_tx.seal(PAYLOAD)
    rx.open(old_tx.seal(PAYLOAD))
    new_tx = Sender(KEY, CanId.DMS_STATUS, trip=2)
    assert rx.open(new_tx.seal(PAYLOAD)) == PAYLOAD
    with pytest.raises(FrameError):
        rx.open(old_frame)
    with pytest.raises(FrameError):
        rx.open(old_tx.seal(PAYLOAD))


def test_counter_keeps_working_past_the_sixteen_bits_on_the_wire():
    tx = Sender(KEY, CanId.DMS_STATUS, trip=1, counter=0xFFFE)
    rx = Receiver(KEY, CanId.DMS_STATUS, last=Freshness(trip=1, counter=0xFFFD))
    for _ in range(4):
        assert rx.open(tx.seal(PAYLOAD)) == PAYLOAD
    assert rx.last.counter == 0x10002


def test_frame_far_ahead_on_the_same_trip_is_accepted():
    tx = Sender(KEY, CanId.DMS_STATUS, trip=1, counter=200_000)
    rx = Receiver(KEY, CanId.DMS_STATUS, last=Freshness(trip=1, counter=5))
    assert rx.open(tx.seal(PAYLOAD)) == PAYLOAD
    assert rx.last == Freshness(1, 200_001)


def test_receiver_joining_a_long_running_sender_on_a_new_trip_is_accepted():
    tx = Sender(KEY, CanId.DMS_STATUS, trip=4, counter=70_000)
    rx = Receiver(KEY, CanId.DMS_STATUS, last=Freshness(trip=3, counter=10))
    assert rx.open(tx.seal(PAYLOAD)) == PAYLOAD
    assert rx.last == Freshness(4, 70_001)


def test_receiver_resumed_after_restart_accepts_only_a_newer_trip():
    same_trip = Sender(KEY, CanId.DMS_STATUS, trip=7, counter=900).seal(PAYLOAD)
    rx = Receiver(KEY, CanId.DMS_STATUS, last=resume_after(7))
    with pytest.raises(FrameError) as err:
        rx.open(same_trip)
    assert err.value.reason is Reject.STALE
    assert rx.open(Sender(KEY, CanId.DMS_STATUS, trip=8).seal(PAYLOAD)) == PAYLOAD


def test_new_trip_callback_fires_once_per_trip_and_not_for_rejected_frames():
    seen = []
    rx = Receiver(KEY, CanId.DMS_STATUS, on_new_trip=seen.append)
    tx = Sender(KEY, CanId.DMS_STATUS, trip=5)
    first = tx.seal(PAYLOAD)
    rx.open(first)
    rx.open(tx.seal(PAYLOAD))
    with pytest.raises(FrameError):
        rx.open(first)
    with pytest.raises(FrameError):
        rx.open(Sender(bytes(16), CanId.DMS_STATUS, trip=9).seal(PAYLOAD))
    rx.open(Sender(KEY, CanId.DMS_STATUS, trip=6).seal(PAYLOAD))
    assert seen == [5, 6]


def test_rejected_frame_does_not_advance_receiver_state():
    tx, rx = pair()
    good = tx.seal(PAYLOAD)
    bad = bytearray(tx.seal(PAYLOAD))
    bad[0] ^= 0x01
    with pytest.raises(FrameError):
        rx.open(bytes(bad))
    assert rx.open(good) == PAYLOAD


@given(bit=st.integers(min_value=0, max_value=FRAME_LEN * 8 - 1))
def test_any_single_bit_flip_is_rejected(bit):
    tx, rx = pair()
    frame = bytearray(tx.seal(PAYLOAD))
    frame[bit // 8] ^= 1 << (bit % 8)
    with pytest.raises(FrameError):
        rx.open(bytes(frame))


@given(payloads=st.lists(st.binary(min_size=7, max_size=7), min_size=1, max_size=30))
def test_frames_open_in_order_and_never_twice(payloads):
    tx, rx = pair()
    frames = [tx.seal(p) for p in payloads]
    assert [rx.open(f) for f in frames] == payloads
    for f in frames:
        with pytest.raises(FrameError):
            rx.open(f)
