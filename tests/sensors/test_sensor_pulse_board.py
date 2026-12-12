"""The laptop side of the pulse sensor board: only signed, fresh, in-order batches are used."""

import asyncio

import pytest
from sensor_board import KEY, OTHER_KEY, FakeSensorBoard, sign

from cabinguard.boards.link import Msg, encode, sensor_key_check
from cabinguard.protocol.ids import Family
from cabinguard.protocol.interfaces import Hint, SensorAdapter
from cabinguard.sensors.pulse_board import PulseBoard


class Rig:
    def __init__(self, board: FakeSensorBoard | None = None, **options) -> None:
        self.t = 2000.0
        self.board = board or FakeSensorBoard()
        self.adapter = PulseBoard(lambda: self.board.cable.open(), KEY, clock=lambda: self.t,
                                  **options)

    def step(self, seconds: float = 0.2, *, emit: bool = True, **batch) -> None:
        """One batch period: the board answers what it was sent, sends a batch, the laptop reads."""
        self.t += seconds
        self.board.cable.settle()
        self.board.pump()
        if emit:
            self.board.emit(**batch)
        self.board.cable.settle()
        self.adapter.poll()
        self.last = self.adapter.evaluate(self.t)  # as run() does, at least twice a second

    def run(self, seconds: float, **batch) -> None:
        for _ in range(round(seconds / 0.2)):
            self.step(**batch)

    def evidence(self):
        return self.last

    def inject(self, packet: bytes) -> None:
        self.board.cable.write(encode(packet))
        self.step(0.0, emit=False)


@pytest.fixture
def rig():
    rig = Rig()
    rig.run(10.0)  # a finger on the sensor, a steady pulse
    assert rig.adapter.counts["accepted"] >= 45
    return rig


def test_it_is_a_sensor_adapter_for_the_cardiac_family():
    adapter: SensorAdapter = Rig().adapter
    assert adapter.name == "pulse_board" and asyncio.iscoroutinefunction(adapter.run)
    evidence = adapter.evaluate(0.0)
    assert (evidence.family, evidence.source, evidence.sqi) == (Family.CARDIAC, "board_ppg", 0.0)


def test_a_session_opens_with_a_fresh_random_nonce():
    first, second = Rig(), Rig()
    first.run(1.0)
    second.run(1.0)
    assert len(first.board.nonces) == 1 and len(first.board.nonces[0]) == 8
    assert first.board.nonces != second.board.nonces


def test_a_steady_pulse_is_trusted_and_scores_nothing(rig):
    evidence = rig.evidence()
    assert evidence.sqi > 0.6 and evidence.score == 0.0 and evidence.hint is Hint.NONE
    assert rig.adapter.heart_rate_bpm == pytest.approx(72, abs=4)
    assert rig.adapter.problem is None


def test_a_pulse_that_stops_under_a_resting_finger_is_reported(rig):
    rig.board.pulse = False
    rig.run(4.0)
    assert rig.evidence().score == 0.0  # half the window still holds the pulse
    rig.run(8.0)
    evidence = rig.evidence()
    assert evidence.score == 1.0 and evidence.hint is Hint.PULSE_LOSS and evidence.sqi > 0.5


def test_the_infrared_channel_is_read_unless_told_otherwise():
    for channel, trusted in (("ir", True), ("red", False)):
        rig = Rig(channel=channel)
        rig.board.red_gain = 0.3  # too dim for contact on the red channel alone
        rig.run(10.0)
        assert (rig.evidence().sqi > 0.6) is trusted
    with pytest.raises(ValueError):
        Rig(channel="green")
    with pytest.raises(ValueError):
        Rig(full_scale=0)
    with pytest.raises(ValueError):
        PulseBoard(lambda: None, b"short key")


@pytest.mark.parametrize("level", [3_000, 262_143])
def test_no_finger_or_a_saturated_sensor_is_no_signal(level):
    rig = Rig()
    rig.board.level = level
    rig.run(10.0)
    assert rig.adapter.counts["accepted"] >= 45  # authentic, but nothing to read in it
    assert rig.evidence().sqi == 0.0 and rig.evidence().score == 0.0


def test_forged_batches_are_not_used(rig):
    board = rig.board
    board.pulse = False  # what the forger wants hidden... or shown: either way it must not count
    accepted = rig.adapter.counts["accepted"]
    for _ in range(45):
        rig.step(key=OTHER_KEY)  # signed with another key
    assert rig.adapter.counts["accepted"] == accepted
    assert rig.adapter.counts["bad_signature"] >= 40
    assert rig.evidence().sqi == 0.0  # nothing authentic for a second: no signal, not an alarm
    assert rig.evidence().score == 0.0


def test_one_flipped_bit_anywhere_spoils_a_batch(rig):
    packet = rig.board.batch()
    accepted = rig.adapter.counts["accepted"]
    for at in range(1, len(packet)):
        rig.inject(packet[:at] + bytes([packet[at] ^ 0x04]) + packet[at + 1:])
    assert rig.adapter.counts["accepted"] == accepted
    rig.inject(packet)
    assert rig.adapter.counts["accepted"] == accepted + 1


def test_replayed_batches_are_not_used(rig):
    accepted = rig.adapter.counts["accepted"]
    for packet in rig.board.sent[-20:]:  # correctly signed, this very session, already seen
        rig.inject(packet)
    assert rig.adapter.counts["accepted"] == accepted and rig.adapter.counts["replayed"] == 20


def test_a_recording_of_an_earlier_session_is_not_used():
    old = Rig()
    old.run(10.0)
    rig = Rig()
    for _ in range(3):
        rig.step(emit=False)
    assert rig.board.nonces and rig.board.nonces != old.board.nonces
    for packet in old.board.sent:  # a healthy pulse, validly signed under the old nonce
        rig.t += 0.2
        rig.inject(packet)
    assert rig.adapter.counts["accepted"] == 0 and rig.evidence().sqi == 0.0


def test_batches_held_back_and_delivered_late_are_not_used(rig):
    held = []
    for _ in range(10):  # two seconds of batches the laptop does not get when they are made
        rig.t += 0.2
        held.append(rig.board.batch())
    rig.t += 2.0
    accepted = rig.adapter.counts["accepted"]
    for packet in held:
        rig.inject(packet)
    # Late, every one; after a second of that the session is given up and the rest no longer
    # verify under the new nonce either.
    counts = rig.adapter.counts
    assert counts["accepted"] == accepted and counts["late"] >= 1
    assert counts["late"] + counts["bad_signature"] == 10


@pytest.mark.parametrize("damage", [
    lambda data: data[:-1],                           # one sample byte short
    lambda data: data + b"\x00",
    lambda data: data[:11] + b"\x00" + data[12:],     # says it carries no samples
    lambda data: data[:11] + b"\x11" + data[12:],     # says it carries seventeen
    lambda data: data[:8] + b"\x00\x00" + data[10:],  # a sample rate of zero
    lambda data: data[:8] + b"\xff\xff" + data[10:],  # 655 Hz from a 25 Hz sensor
    lambda data: data[:10] + b"\x80" + data[11:],     # a flag this version does not know
])
def test_a_malformed_batch_is_refused_even_when_correctly_signed(rig, damage):
    packet = rig.board.batch()
    data = damage(packet[1:-16])
    accepted = rig.adapter.counts["accepted"]
    rig.inject(bytes([Msg.BATCH]) + data + sign(KEY, rig.board.nonce, data))
    assert rig.adapter.counts["accepted"] == accepted and rig.adapter.counts["malformed"] == 1


def test_lost_bytes_cost_single_batches_and_the_pulse_is_still_read(rig):
    board = rig.board
    for i in range(50):
        wire = encode(board.batch())
        if i % 10 == 3:
            wire = wire[:9] + wire[10:]  # a byte lost on the line
        if i % 10 == 7:
            wire = b"\xff\xfe" + wire  # noise before a packet
        board.cable.write(wire)
        rig.step(emit=False)
    assert rig.adapter.counts["gaps"] == 5
    assert rig.evidence().sqi > 0.5 and rig.evidence().score == 0.0


def test_a_silent_board_is_no_signal_and_is_asked_again_with_a_new_nonce(rig):
    rig.board.silent = True
    rig.run(0.8)
    assert rig.evidence().sqi > 0.0  # eight seconds of pulse do not vanish in under a second
    rig.run(0.6)
    assert rig.evidence().sqi == 0.0 and rig.evidence().score == 0.0
    rig.board.silent = False
    rig.board.nonce = None  # it restarted: no session until it is asked
    rig.run(3.0)
    assert len(rig.board.nonces) == 2 and rig.board.nonces[0] != rig.board.nonces[1]
    rig.run(8.0)
    assert rig.evidence().sqi > 0.6


@pytest.mark.parametrize("change, words", [
    ({"key": OTHER_KEY, "key_check": sensor_key_check(OTHER_KEY)}, "different key"),
    ({"provisioned": False}, "provision"),
    ({"kind": 1}, "ECU board"),
    ({"fault": 3}, "MAX30102"),
])
def test_a_board_that_cannot_be_used_is_reported(change, words):
    rig = Rig()
    vars(rig.board).update(change)
    rig.run(3.0)
    assert words in rig.adapter.problem and rig.evidence().sqi == 0.0


def test_unplugging_is_survived_and_the_board_is_found_again(rig):
    rig.board.cable.unplug()
    for _ in range(10):
        rig.t += 0.2
        rig.adapter.poll()
    assert "port" in rig.adapter.problem and rig.adapter.evaluate(rig.t).sqi == 0.0
    rig.board = FakeSensorBoard()
    rig.run(12.0)
    assert rig.adapter.problem is None and rig.evidence().sqi > 0.6


def test_only_evidence_leaves_the_adapter(rig):
    class Sink:
        def __init__(self):
            self.got = []

        def put(self, evidence):
            self.got.append(evidence)

    async def go():
        sink = Sink()
        fast = PulseBoard(lambda: rig.board.cable.open(), KEY, period_s=0.02, poll_s=0.005)
        task = asyncio.create_task(fast.run(sink))
        await asyncio.sleep(0.15)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        fast.close()
        return sink.got

    rig.adapter.close()
    got = asyncio.run(go())
    assert len(got) >= 3 and all(e.family is Family.CARDIAC and e.source == "board_ppg"
                                 for e in got)


def test_the_key_is_not_kept_where_a_dump_of_the_adapter_would_show_it(rig):
    assert KEY.hex() not in repr(vars(rig.adapter)) and repr(KEY) not in repr(vars(rig.adapter))
    assert KEY.hex() not in repr(rig.adapter)
