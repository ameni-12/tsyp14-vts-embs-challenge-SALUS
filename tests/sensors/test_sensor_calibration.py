"""Recording raw sensor samples and checking the UNVALIDATED thresholds against them."""

import json
import stat

import pytest

from salus.protocol.interfaces import SampleBatch
from salus.sensors import calibration, synth
from salus.sensors.recorder import Recorder


class _Keep:
    def __init__(self):
        self.batches = []

    def put_samples(self, batch):
        self.batches.append(batch)


def _record(tmp_path, name, signal):
    rec = Recorder(tmp_path / "rec")
    sink = rec.wrap(_Keep(), name)
    for batch in synth.to_batches(signal):
        sink.put_samples(batch)
    rec.close()
    return tmp_path / "rec"


def test_the_recorder_passes_batches_on_and_keeps_them_owner_only(tmp_path):
    rec = Recorder(tmp_path / "rec")
    keep = _Keep()
    sink = rec.wrap(keep, "board")
    batch = SampleBatch("ppg", 25.0, 10.0, {"red": (190.0, 191.0)})
    sink.put_samples(batch)
    rec.close()
    assert keep.batches == [batch]
    path = tmp_path / "rec" / "board_ppg.jsonl"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / "rec").stat().st_mode) == 0o700
    line = json.loads(path.read_text().splitlines()[0])
    assert line == {"kind": "ppg", "fs": 25.0, "t": 10.0, "channels": {"red": [190.0, 191.0]}}


def test_the_recorder_refuses_odd_names(tmp_path):
    with pytest.raises(ValueError):
        Recorder(tmp_path / "rec").wrap(_Keep(), "../escape")


def test_normal_driving_gives_no_false_alarm_and_keeps_the_thresholds(tmp_path):
    rec = _record(tmp_path, "board", synth.ppg_normal(120.0, bpm=70.0, seed=2))
    _record(tmp_path, "wheel", synth.imu_steering(120.0, seed=2))
    report = calibration.analyse(rec, label="normal")
    ppg, imu = report["board_ppg"], report["wheel_imu"]
    assert ppg["false_alarm_windows"] == 0 and imu["false_alarm_windows"] == 0
    assert all(check["verdict"] == "ok" for check in ppg["checks"] + imu["checks"])
    assert 60 < ppg["heart_rate_bpm"]["p50"] < 80


def test_a_road_that_shakes_like_a_seizure_is_flagged(tmp_path):
    rec = _record(tmp_path, "wheel", synth.imu_rhythmic(60.0, onset_s=5.0, seed=4))
    report = calibration.analyse(rec, label="normal")["wheel_imu"]
    assert report["false_alarm_windows"] > 0
    rhythm = next(c for c in report["checks"] if c["name"] == "RHYTHM_RMS_MIN")
    assert rhythm["verdict"] == "too close"
    assert rhythm["suggested"] > rhythm["current"]


def test_event_recordings_report_detection_instead(tmp_path):
    rec = _record(tmp_path, "board",
                  synth.ppg_pulse_loss(60.0, loss_at_s=20.0, seed=5))
    report = calibration.analyse(rec, label="event")["board_ppg"]
    assert report["detected_windows"] > 0


def test_the_report_reads_as_text(tmp_path):
    rec = _record(tmp_path, "phone", synth.ppg_normal(60.0, seed=1))
    text = calibration.render(calibration.analyse(rec, label="normal"))
    assert "phone_ppg" in text and "CONTACT_DC_LOW" in text
