import pytest

from cabinguard.protocol.ids import Family
from cabinguard.protocol.interfaces import MAX_BATCH_SAMPLES, Evidence, SampleBatch


def test_evidence_rejects_score_outside_zero_to_one():
    with pytest.raises(ValueError):
        Evidence(Family.CARDIAC, "phone-ppg", t=0.0, score=1.2, sqi=1.0)


def test_sample_batch_holds_equal_length_channels():
    batch = SampleBatch(kind="imu", fs=50.0, t=1.0, channels={"ax": (0.0, 0.1), "ay": (0.0, 0.2)})
    assert batch.n == 2


def test_sample_batch_rejects_unequal_channels():
    with pytest.raises(ValueError):
        SampleBatch(kind="imu", fs=50.0, t=1.0, channels={"ax": (0.0,), "ay": (0.0, 0.2)})


def test_sample_batch_rejects_unknown_kind():
    with pytest.raises(ValueError):
        SampleBatch(kind="video", fs=30.0, t=0.0, channels={"red": (1.0,)})


@pytest.mark.parametrize("fs", [0.0, -5.0, 5000.0])
def test_sample_batch_rejects_implausible_rates(fs):
    with pytest.raises(ValueError):
        SampleBatch(kind="ppg", fs=fs, t=0.0, channels={"red": (1.0,)})


def test_sample_batch_rejects_oversized_batches():
    with pytest.raises(ValueError):
        SampleBatch(kind="ppg", fs=30.0, t=0.0, channels={"red": (0.0,) * (MAX_BATCH_SAMPLES + 1)})


def test_sample_batch_rejects_non_finite_values():
    with pytest.raises(ValueError):
        SampleBatch(kind="ppg", fs=30.0, t=0.0, channels={"red": (float("nan"),)})
