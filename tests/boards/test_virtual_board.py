"""The virtual pulse sensor board: the firmware's serial protocol, run in-process for the demo.

It is read by the real PulseBoard adapter, so the demo pulse passes the same checks as the
real board's: signed batches under a per-session nonce, rising sequence numbers, no lag.
"""

import numpy as np
import pytest

from salus.boards.virtual import VirtualSensorBoard
from salus.protocol.interfaces import Hint
from salus.sensors import synth
from salus.sensors.pulse_board import PulseBoard

KEY = bytes(range(32))


def _drive(board_key: bytes, adapter_key: bytes, signal, seconds: float):
    t = [500.0]
    clock = lambda: t[0]
    board = VirtualSensorBoard(board_key, signal, clock=clock)
    adapter = PulseBoard(lambda: board, adapter_key, clock=clock)
    evidence = []
    for step in range(int(seconds * 50)):
        t[0] = 500.0 + step * 0.02
        adapter.poll()
        if step % 25 == 0:
            evidence.append(adapter.evaluate(t[0]))
    return board, adapter, evidence


def _pulse(bpm=72.0, seconds=40.0):
    return synth.ppg_normal(seconds, bpm=bpm, fs=25.0, seed=3, t0=500.0)


def test_a_healthy_pulse_reaches_the_adapter_through_signed_batches():
    _, adapter, evidence = _drive(KEY, KEY, _pulse(), 30.0)
    assert adapter.counts["accepted"] > 80  # ~25 samples/s in batches of 8
    assert adapter.counts["bad_signature"] == adapter.counts["replayed"] == 0
    assert 65 < adapter.heart_rate_bpm < 80
    assert evidence[-1].sqi > 0.5 and evidence[-1].score < 0.5


def test_pulse_loss_is_seen_by_the_adapter():
    signal = synth.ppg_pulse_loss(60.0, loss_at_s=20.0, bpm=78.0, fs=25.0, seed=3, t0=500.0)
    _, _, evidence = _drive(KEY, KEY, signal, 50.0)
    assert evidence[-1].hint is Hint.PULSE_LOSS and evidence[-1].score > 0.9


def test_a_board_with_another_key_is_refused():
    _, adapter, evidence = _drive(bytes(range(1, 33)), KEY, _pulse(), 5.0)
    assert adapter.counts["accepted"] == 0
    assert "different key" in (adapter.problem or "")
    assert evidence[-1].sqi == 0.0  # no signal, never an alarm


def test_batches_follow_the_firmware_limits():
    board, _, _ = _drive(KEY, KEY, _pulse(), 5.0)
    assert board.batches_sent > 0
    assert board.max_batch <= 8  # MAX_SAMPLES_PER_POLL in firmware/core/sal_sensor_app.c


def test_the_board_refuses_a_signal_it_cannot_stream():
    with pytest.raises(ValueError):
        VirtualSensorBoard(KEY, synth.Signal("ppg", 25.0, 0.0, {"red": np.zeros(3)}),
                           clock=lambda: 0.0, full_scale=0.0)


def test_accepted_batches_can_be_tapped_for_recording():
    t = [500.0]
    clock = lambda: t[0]
    board = VirtualSensorBoard(KEY, _pulse(), clock=clock)
    tapped = []

    class Tap:
        def put_samples(self, batch):
            tapped.append(batch)

    adapter = PulseBoard(lambda: board, KEY, clock=clock, tap=Tap())
    for step in range(250):
        t[0] = 500.0 + step * 0.02
        adapter.poll()
    assert len(tapped) == adapter.counts["accepted"] > 0
    assert tapped[0].kind == "ppg" and tapped[0].fs == 25.0
