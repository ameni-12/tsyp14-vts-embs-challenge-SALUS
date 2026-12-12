"""The pulse adapter against the sensor firmware itself (host build) with its MAX30102 model.

Real time: the pulse pipeline needs five seconds of signal before it trusts a pulse.
"""

import asyncio
import time

from firmware_bench import Simulator, Wire

from cabinguard.boards import __main__ as boards_cli
from cabinguard.boards.link import SENSOR_KEY_NAME, Decoder, Msg, encode
from cabinguard.protocol.ids import Family
from cabinguard.protocol.interfaces import Hint
from cabinguard.protocol.keys import state_dir
from cabinguard.sensors import pulse_board


class Sink:
    def __init__(self) -> None:
        self.got = []

    def put(self, evidence) -> None:
        self.got.append(evidence)


def test_signed_pulse_from_the_real_firmware_reaches_the_pipeline(firmware, tmp_path, capsys):
    wire = Wire()
    sim = Simulator(firmware / "sensor_sim", wire, tmp_path / "sensor.flash")
    try:
        # The key goes onto the board with the same command the user runs.
        assert boards_cli.main(["provision", "sensor", "--port", wire.laptop_path]) == 0
        key = (state_dir() / SENSOR_KEY_NAME).read_bytes()
        assert key.hex() not in "".join(capsys.readouterr())
        adapter = pulse_board.connect(wire.laptop_path, key, period_s=0.25)
        sink = Sink()

        async def scenario() -> None:
            task = asyncio.create_task(adapter.run(sink))
            await asyncio.sleep(9.0)
            steady = sink.got[-1]
            assert steady.family is Family.CARDIAC and steady.source == "board_ppg"
            assert steady.sqi > 0.5 and steady.score == 0.0, steady
            assert 66 <= adapter.heart_rate_bpm <= 78  # the model beats 72 times a minute
            accepted = adapter.counts["accepted"]
            assert accepted >= 35 and adapter.counts["bad_signature"] == 0

            # Someone on the line plays the board's own batches back, and adds one of his own.
            recorded = [p for p in Decoder().feed(bytes(wire.to_laptop_log))
                        if p[0] == Msg.BATCH]
            assert len(recorded) >= accepted
            for packet in recorded[-10:]:
                wire.to_laptop(encode(packet))
            wire.to_laptop(encode(recorded[-1][:-1] + bytes([recorded[-1][-1] ^ 1])))
            await asyncio.sleep(0.5)
            assert adapter.counts["replayed"] == 10 and adapter.counts["bad_signature"] == 1

            sim.press_button()  # the model's pulse stops; the finger stays on the sensor
            await asyncio.sleep(12.0)
            lost = sink.got[-1]
            assert lost.hint is Hint.PULSE_LOSS and lost.score > 0.8 and lost.sqi > 0.5, lost
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        asyncio.run(scenario())
        assert adapter.problem is None and adapter.counts["late"] == 0
        assert key not in bytes(wire.to_laptop_log)  # the board never sends its key back

        # A recording of that whole session does nothing for a new adapter: other nonce.
        log = bytes(wire.to_laptop_log)
        sim.power_off()
        fresh = pulse_board.connect(wire.laptop_path, key)
        fresh.poll()
        wire.to_laptop(log)
        end = time.monotonic() + 0.5
        while time.monotonic() < end:
            fresh.poll()
            time.sleep(0.01)
        assert fresh.counts["accepted"] == 0 and fresh.counts["bad_signature"] > 30
        assert fresh.evaluate(time.monotonic()).sqi == 0.0
        fresh.close()
    finally:
        if sim.proc.poll() is None:
            sim.power_off()
        wire.close()
