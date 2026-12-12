"""The asyncio wiring and the command line, in real time against the fake ECU."""

import asyncio
import contextlib
import subprocess
import sys
import time

import pytest
from dms_fake_ecu import FakeEcu
from dms_rig import RecordingHmi

from cabinguard.dms import __main__ as cli
from cabinguard.dms.app import DmsApp
from cabinguard.protocol import keys
from cabinguard.protocol.bus import Segment, open_bus
from cabinguard.protocol.ids import AckStatus, EventClass, Family, SystemState
from cabinguard.protocol.interfaces import Evidence, HmiEvent
from cabinguard.protocol.sealed import open_sealed

S = SystemState


async def stop(task: asyncio.Task) -> None:
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


async def wait_for(condition, timeout_s: float) -> None:
    deadline = time.monotonic() + timeout_s
    while not condition():
        assert time.monotonic() < deadline, "condition not met in time"
        await asyncio.sleep(0.02)


@pytest.fixture
async def ecu():
    ecu = FakeEcu(time.monotonic)

    async def drive() -> None:
        while True:
            ecu.step()
            await asyncio.sleep(0.02)

    task = asyncio.create_task(drive())
    yield ecu
    await stop(task)
    ecu.close()


@pytest.fixture
def bus():
    bus = open_bus(Segment.DMS)
    yield bus
    bus.shutdown()


class CalmAdapter:
    name = "calm"

    def __init__(self) -> None:
        self.cancelled = False

    async def run(self, sink) -> None:
        try:
            while True:
                now = time.monotonic()
                sink.put(Evidence(Family.CARDIAC, "ppg", now, 0.05, 0.9))
                sink.put(Evidence(Family.MOTION, "webcam", now, 0.05, 0.9))
                await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            self.cancelled = True
            raise


class CrashingAdapter:
    name = "crashing"

    async def run(self, sink) -> None:
        raise RuntimeError("camera unplugged")


class CrashingHmi:
    def __init__(self) -> None:
        self.calls = 0

    async def publish(self, event: HmiEvent) -> None:
        self.calls += 1
        raise ConnectionError("phone gone")


async def test_run_sends_the_heartbeat_at_ten_hertz_and_publishes_to_the_hmi(ecu, bus):
    hmi = RecordingHmi()
    task = asyncio.create_task(DmsApp(hmi=hmi, bus=bus).run())
    await asyncio.sleep(1.05)
    await stop(task)
    assert 9 <= len(ecu.statuses) <= 12
    assert hmi.events == [HmiEvent(S.DEGRADED, lost_sensor="cardiac")]


async def test_adapters_feed_the_store_and_are_cancelled_with_the_app(ecu, bus):
    adapter, hmi = CalmAdapter(), RecordingHmi()
    app = DmsApp(hmi=hmi, bus=bus, adapters=[adapter])
    task = asyncio.create_task(app.run())
    await asyncio.sleep(0.4)
    assert app.machine.state is S.MONITORING
    assert hmi.events == []
    await stop(task)
    assert adapter.cancelled


async def test_a_crashing_adapter_is_a_lost_sensor_not_a_dead_dms(ecu, bus):
    app = DmsApp(hmi=RecordingHmi(), bus=bus, adapters=[CrashingAdapter(), CalmAdapter()])
    task = asyncio.create_task(app.run())
    await asyncio.sleep(0.45)
    assert not task.done()
    assert app.machine.state is S.MONITORING
    assert len(ecu.statuses) >= 3
    await stop(task)


async def test_a_failing_hmi_does_not_stop_the_heartbeat(ecu, bus):
    hmi = CrashingHmi()
    task = asyncio.create_task(DmsApp(hmi=hmi, bus=bus).run())
    await asyncio.sleep(0.45)
    assert not task.done()
    assert hmi.calls == 1
    assert len(ecu.statuses) >= 3
    await stop(task)


async def test_scenario_cardiac_runs_to_mrm_requested_and_on_to_the_sealed_report(ecu):
    hmi = RecordingHmi()
    task = asyncio.create_task(cli.run(["--scenario", "cardiac", "--position", "36.8,10.18"],
                                       hmi=hmi))
    try:
        await wait_for(lambda: S.MRM_REQUESTED in hmi.states, 20.0)
        assert hmi.states[:4] == [S.SUSPECT, S.ALERT, S.VERIFICATION, S.MRM_REQUESTED]
        await wait_for(lambda: len(ecu.emergency) == 3, 5.0)
    finally:
        await stop(task)
    assert ecu.status is AckStatus.ACCEPTED
    assert ecu.bad_frames == 0
    assert hmi.events[-1] == HmiEvent(S.STOPPED, first_aid=EventClass.C1_CARDIAC)
    psap_key = (keys.state_dir() / keys.PSAP_KEY_NAME).read_bytes()
    info = open_sealed(psap_key, ecu.emergency[0])
    assert info.event_class is EventClass.C1_CARDIAC
    assert (info.lat_deg, info.lon_deg) == pytest.approx((36.8, 10.18))


def test_main_runs_a_scenario_for_the_given_duration(capsys):
    assert cli.main(["--scenario", "normal", "--duration", "0.3"]) == 0
    assert "normal" in capsys.readouterr().out


def test_console_shows_the_states_as_they_come(capsys):
    assert cli.main(["--scenario", "cardiac", "--duration", "3.2"]) == 0
    assert "SUSPECT" in capsys.readouterr().out


@pytest.mark.parametrize("argv", [
    ["--scenario", "nope"],
    [],
    ["--scenario", "normal", "--duration", "0"],
    ["--scenario", "normal", "--position", "91,0"],
    ["--scenario", "normal", "--position", "here"],
])
def test_bad_command_lines_are_refused(argv, capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(argv)
    assert exit_info.value.code == 2
    assert capsys.readouterr().err


def test_python_dash_m_starts_the_dms():
    done = subprocess.run([sys.executable, "-m", "cabinguard.dms", "--scenario", "normal",
                           "--duration", "0.5"], check=False, capture_output=True, text=True,
                          timeout=30)
    assert done.returncode == 0, done.stderr
    assert "normal" in done.stdout
