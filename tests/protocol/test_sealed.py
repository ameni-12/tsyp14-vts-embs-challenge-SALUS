import pytest

from salus.protocol.ids import SEALED_LEN, EventClass, Family
from salus.protocol.sealed import EmergencyInfo, SealError, open_sealed, seal

KEY = bytes(range(32))
INFO = EmergencyInfo(
    event_class=EventClass.C1_CARDIAC,
    confidence_pct=81,
    families=frozenset({Family.CARDIAC, Family.RESPONSIVENESS}),
    unix_time=1_797_000_000,
    lat_deg=36.80650,
    lon_deg=10.18150,
    speed_kmh=0,
    event_id=7,
)


def test_sealed_report_is_one_fd_frame_and_opens_to_the_same_report():
    blob = seal(KEY, INFO)
    assert len(blob) == SEALED_LEN
    out = open_sealed(KEY, blob)
    assert out.lat_deg == pytest.approx(INFO.lat_deg, abs=1e-5)
    assert out.lon_deg == pytest.approx(INFO.lon_deg, abs=1e-5)
    assert (out.event_class, out.confidence_pct, out.families, out.unix_time, out.event_id) == (
        INFO.event_class, INFO.confidence_pct, INFO.families, INFO.unix_time, INFO.event_id)


def test_two_seals_of_the_same_report_differ():
    assert seal(KEY, INFO) != seal(KEY, INFO)


def test_blob_length_does_not_depend_on_the_event_class():
    other = EmergencyInfo(**{**INFO.__dict__, "event_class": EventClass.C2_SEIZURE})
    a, b = seal(KEY, INFO), seal(KEY, other)
    assert len(a) == len(b)


def test_report_does_not_open_under_another_key():
    with pytest.raises(SealError):
        open_sealed(bytes(32), seal(KEY, INFO))


def test_tampered_report_does_not_open():
    blob = bytearray(seal(KEY, INFO))
    blob[20] ^= 0x01
    with pytest.raises(SealError):
        open_sealed(KEY, bytes(blob))


def test_wrong_length_does_not_open():
    with pytest.raises(SealError):
        open_sealed(KEY, b"\x00" * 47)


def test_sealing_needs_a_256_bit_key():
    with pytest.raises(ValueError):
        seal(bytes(16), INFO)


@pytest.mark.parametrize("field,value", [("event_id", 70_000), ("speed_kmh", 300), ("unix_time", -1)])
def test_out_of_range_field_is_refused_with_a_value_error(field, value):
    with pytest.raises(ValueError):
        seal(KEY, EmergencyInfo(**{**INFO.__dict__, field: value}))


def test_vitals_travel_in_the_report_and_default_to_not_measured():
    from salus.protocol.sealed import NOT_MEASURED

    assert SEALED_LEN == 64
    plain = open_sealed(KEY, seal(KEY, INFO))
    assert (plain.pulse_bpm, plain.pulse_irregular_pct, plain.ecg_bpm,
            plain.ecg_ventricular_pct, plain.vitals_simulated) == (0, NOT_MEASURED, 0,
                                                                   NOT_MEASURED, False)
    vitals = {"pulse_bpm": 74, "pulse_irregular_pct": 3, "ecg_bpm": 76,
              "ecg_ventricular_pct": 20, "vitals_simulated": True}
    out = open_sealed(KEY, seal(KEY, EmergencyInfo(**{**INFO.__dict__, **vitals})))
    assert {k: getattr(out, k) for k in vitals} == vitals


def test_vitals_out_of_range_are_refused():
    with pytest.raises(ValueError):
        seal(KEY, EmergencyInfo(**{**INFO.__dict__, "pulse_bpm": 300}))


def test_ecg_rhythm_and_breathing_travel_in_the_report_and_default_to_not_measured():
    from salus.protocol.sealed import NOT_MEASURED, EcgRhythm

    plain = open_sealed(KEY, seal(KEY, INFO))
    assert (plain.ecg_rhythm, plain.breaths_per_min) == (EcgRhythm.NOT_MEASURED, NOT_MEASURED)
    stopped = open_sealed(KEY, seal(KEY, EmergencyInfo(**{**INFO.__dict__, "breaths_per_min": 0})))
    assert stopped.breaths_per_min == 0  # 0 is "no breathing", not "not measured"
    extra = {"ecg_rhythm": EcgRhythm.NO_BEATS, "breaths_per_min": 14}
    out = open_sealed(KEY, seal(KEY, EmergencyInfo(**{**INFO.__dict__, **extra})))
    assert (out.ecg_rhythm, out.breaths_per_min) == (EcgRhythm.NO_BEATS, 14)
    assert len(seal(KEY, EmergencyInfo(**{**INFO.__dict__, **extra}))) == SEALED_LEN
