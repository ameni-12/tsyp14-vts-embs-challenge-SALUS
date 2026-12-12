import os
import stat

import can
import pytest

from cabinguard.protocol import bus as bus_module
from cabinguard.protocol.bus import Segment, is_plain_data_frame, open_bus, to_message
from cabinguard.protocol.ids import CanId, RequestType
from cabinguard.protocol.keys import load_or_create_key, load_rx_trip, save_rx_trip
from cabinguard.protocol.permit import check_permit, derive_permit
from cabinguard.protocol.secure_frame import FRAME_LEN

KEY = bytes(range(16))


def test_permit_is_a_32_bit_value_bound_to_nonce_and_request_fields():
    permit = derive_permit(KEY, nonce=0x11223344, request_type=RequestType.MRM_STOP,
                           decel_limit_dms2=25, accel_inhibit=True)
    assert 0 <= permit < 1 << 32
    assert check_permit(KEY, permit, nonce=0x11223344, request_type=RequestType.MRM_STOP,
                        decel_limit_dms2=25, accel_inhibit=True)


@pytest.mark.parametrize("change", [
    {"nonce": 0x11223345},
    {"decel_limit_dms2": 24},
    {"accel_inhibit": False},
])
def test_permit_fails_when_any_bound_field_changes(change):
    fields = {"nonce": 0x11223344, "request_type": RequestType.MRM_STOP,
              "decel_limit_dms2": 25, "accel_inhibit": True}
    permit = derive_permit(KEY, **fields)
    assert not check_permit(KEY, permit, **{**fields, **change})


def test_permit_fails_under_another_key():
    fields = {"nonce": 1, "request_type": RequestType.MRM_STOP,
              "decel_limit_dms2": 25, "accel_inhibit": True}
    assert not check_permit(bytes(16), derive_permit(KEY, **fields), **fields)


def test_key_file_is_created_owner_only_and_reloads_identically(tmp_path):
    path = tmp_path / "can.key"
    key = load_or_create_key(path, length=16)
    assert len(key) == 16
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert load_or_create_key(path, length=16) == key


def test_key_file_readable_by_others_is_refused(tmp_path):
    path = tmp_path / "can.key"
    load_or_create_key(path, length=16)
    os.chmod(path, 0o644)
    with pytest.raises(PermissionError):
        load_or_create_key(path, length=16)


def test_key_file_of_wrong_length_is_refused(tmp_path):
    path = tmp_path / "can.key"
    load_or_create_key(path, length=16)
    with pytest.raises(ValueError):
        load_or_create_key(path, length=32)


def test_twenty_byte_frame_crosses_the_virtual_bus_as_can_fd(monkeypatch):
    monkeypatch.setenv("CABINGUARD_BUS", "virtual")
    data = bytes(range(FRAME_LEN))
    with open_bus(Segment.DMS) as tx, open_bus(Segment.DMS) as rx:
        tx.send(to_message(CanId.DMS_STATUS, data))
        msg = rx.recv(timeout=1.0)
    assert msg is not None
    assert (msg.arbitration_id, bytes(msg.data), msg.is_fd) == (CanId.DMS_STATUS, data, True)


def test_segments_are_isolated_from_each_other(monkeypatch):
    monkeypatch.setenv("CABINGUARD_BUS", "virtual")
    with open_bus(Segment.DMS) as tx, open_bus(Segment.CHASSIS) as other:
        tx.send(to_message(CanId.DMS_STATUS, bytes(FRAME_LEN)))
        assert other.recv(timeout=0.1) is None


def test_to_message_rejects_lengths_that_are_not_valid_can_fd_sizes():
    with pytest.raises(ValueError):
        to_message(CanId.DMS_STATUS, bytes(21))


def test_unknown_backend_is_refused(monkeypatch):
    monkeypatch.setenv("CABINGUARD_BUS", "bogus")
    with pytest.raises(ValueError):
        open_bus(Segment.DMS)


def test_segments_are_isolated_on_the_udp_backend(monkeypatch):
    monkeypatch.setenv("CABINGUARD_BUS", "udp")
    # Test-only groups and ports with the same shape as the real ones (one port per segment):
    # on the real ones a running demo's gateway would forward the frame to the other segment.
    monkeypatch.setattr(bus_module, "_UDP", {Segment.DMS: ("239.74.163.12", 43213),
                                             Segment.CHASSIS: ("239.74.163.13", 43214)})
    try:
        tx, same, other = open_bus(Segment.DMS), open_bus(Segment.DMS), open_bus(Segment.CHASSIS)
    except OSError:
        pytest.skip("UDP multicast is not available on this machine")
    with tx, same, other:
        tx.send(to_message(CanId.DMS_STATUS, bytes(FRAME_LEN)))
        assert same.recv(timeout=1.0) is not None
        assert other.recv(timeout=0.2) is None


def test_received_trip_is_remembered_and_never_goes_down(tmp_path):
    assert load_rx_trip("ecu-status", tmp_path) == 0
    save_rx_trip("ecu-status", 9, tmp_path)
    save_rx_trip("ecu-status", 4, tmp_path)
    assert load_rx_trip("ecu-status", tmp_path) == 9
    assert load_rx_trip("ecu-request", tmp_path) == 0


@pytest.mark.parametrize("flags", [
    {"is_extended_id": True},
    {"is_remote_frame": True, "data": None, "dlc": 0},
    {"is_error_frame": True},
])
def test_extended_remote_and_error_frames_are_not_plain_data_frames(flags):
    fields = {"arbitration_id": int(CanId.MRM_REQUEST), "data": bytes(8), "is_extended_id": False, **flags}
    assert not is_plain_data_frame(can.Message(**fields))


def test_ordinary_frame_is_a_plain_data_frame():
    assert is_plain_data_frame(to_message(CanId.MRM_REQUEST, bytes(FRAME_LEN)))
