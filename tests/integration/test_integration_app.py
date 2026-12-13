"""The combined DMS process (`python -m salus`): sensors + phone page + DMS core."""

import asyncio
import time
import warnings

from salus.app import PostureSplit, build_parser, build_system, run
from salus.protocol.ids import Family, SystemState
from salus.protocol.interfaces import Evidence, Hint, HmiEvent

with warnings.catch_warnings():
    warnings.filterwarnings("ignore", message=r"Using `httpx` with `starlette.testclient`")
    from starlette.testclient import TestClient


class Collect:
    def __init__(self) -> None:
        self.items: list[Evidence] = []

    def put(self, evidence: Evidence) -> None:
        self.items.append(evidence)


def test_head_drop_seen_by_the_webcam_also_counts_as_motion_evidence():
    out = Collect()
    seen = Evidence(Family.RESPONSIVENESS, "webcam", 10.0, 0.8, 0.7, Hint.COLLAPSE)
    PostureSplit(out).put(seen)
    assert out.items == [seen, Evidence(Family.MOTION, "webcam-posture", 10.0, 0.8, 0.7,
                                        Hint.COLLAPSE)]


def test_closed_eyes_are_no_motion_evidence_and_do_not_dilute_the_wheel_sensor():
    out = Collect()
    seen = Evidence(Family.RESPONSIVENESS, "webcam", 10.0, 0.8, 0.7, Hint.NO_RESPONSE)
    PostureSplit(out).put(seen)
    posture = out.items[1]
    assert out.items[0] == seen
    assert (posture.family, posture.score, posture.sqi) == (Family.MOTION, 0.0, 0.0)


async def test_scripted_run_needs_neither_phone_nor_webcam(capsys):
    code = await run(["--scenario", "normal", "--duration", "0.6", "--no-phone", "--no-webcam"])
    assert code == 0
    assert "normal" in capsys.readouterr().out


def test_with_nothing_to_monitor_the_command_refuses_to_start():
    args = build_parser().parse_args(["--no-phone", "--no-webcam"])
    try:
        build_system(args)
    except SystemExit as exit_:
        assert exit_.code == 2
    else:
        raise AssertionError("started with no sensors and no scenario")


def test_phone_button_press_reaches_the_dms_and_alerts_reach_the_phone():
    system = build_system(build_parser().parse_args(["--no-webcam", "--port", "8444"]))
    try:
        assert [adapter.name for adapter in system.adapters] == ["phone"]
        origin = "https://127.0.0.1:8444"
        with (TestClient(system.web_app, base_url=origin) as client,
              client.websocket_connect("/ws", headers={"origin": origin}) as ws):
            ws.send_json({"type": "hello", "token": system.token})
            while ws.receive_json()["type"] != "paired":
                pass
            asyncio.run(system.hmi.publish(HmiEvent(SystemState.ALERT, challenge_id=3)))
            while (message := ws.receive_json()).get("challenge_id") != 3:
                assert message["type"] == "hb"
            ws.send_json({"type": "response", "challenge_id": 3})
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and system.dms.store.decide().response_t is None:
                time.sleep(0.01)
        assert system.dms.store.decide().response_t is not None
    finally:
        system.close()


def test_the_pulse_sensor_board_is_an_adapter_only_when_its_port_is_given():
    from salus.boards.link import SENSOR_KEY_NAME
    from salus.protocol.keys import state_dir

    assert build_parser().parse_args([]).sensor_serial is None
    args = build_parser().parse_args(
        ["--no-phone", "--no-webcam", "--sensor-serial", "/dev/ttyUSB-not-plugged-in"])
    system = build_system(args)  # enough to monitor; opens no port, so a missing board is fine
    try:
        assert [adapter.name for adapter in system.adapters] == ["pulse_board"]
        key_file = state_dir() / SENSOR_KEY_NAME
        assert key_file.stat().st_size == 32 and key_file.stat().st_mode & 0o777 == 0o600
    finally:
        system.close()


def test_a_nonsense_full_scale_is_refused_before_anything_opens():
    args = build_parser().parse_args(
        ["--no-phone", "--no-webcam", "--sensor-serial", "/dev/ttyUSB0",
         "--sensor-full-scale", "0"])
    try:
        build_system(args)
    except SystemExit as exit_:
        assert "full-scale" in str(exit_.code)
    else:
        raise AssertionError("started with a full scale of zero")


def test_the_demo_runs_on_virtual_hardware_and_leaves_the_phone_to_talk():
    args = build_parser().parse_args(["--demo", "cardiac", "--no-phone", "--no-webcam"])
    system = build_system(args)
    try:
        names = [adapter.name for adapter in system.adapters]
        assert names == ["pulse_board", "wheel_imu", "demo"]  # no phone sensor in the demo
    finally:
        system.close()



def test_raw_samples_are_recorded_only_when_asked(tmp_path):
    assert build_parser().parse_args([]).record is None
    args = build_parser().parse_args(["--no-webcam", "--record", str(tmp_path / "rec")])
    system = build_system(args)
    try:
        assert system.recorder is not None and system.recorder.directory == tmp_path / "rec"
    finally:
        system.close()


def test_the_demo_start_line_names_an_event_only_when_the_story_has_one(capsys):
    for story, expected, absent in (("normal", "no event", "event at"),
                                    ("seizure", "event at 25 s", "no event")):
        args = build_parser().parse_args(
            ["--demo", story, "--no-phone", "--no-webcam", "--demo-event-at", "25"])
        build_system(args).close()
        line = capsys.readouterr().out
        assert expected in line and absent not in line


def _keys_file():
    import os

    from salus.assistant.clients import KEYS_FILE_NAME
    from salus.protocol.keys import state_dir

    path = state_dir() / KEYS_FILE_NAME
    path.write_text("TAPRA_API_KEY=t-key\nGEMINI_API_KEY=g-key\n")
    os.chmod(path, 0o600)


def test_the_assistant_starts_by_itself_when_its_keys_are_found():
    _keys_file()
    system = build_system(build_parser().parse_args(["--no-webcam", "--port", "8444"]))
    try:
        assert system.assistant_app is not None
    finally:
        system.close()


def test_without_keys_the_dms_runs_and_says_how_to_add_them(capsys):
    system = build_system(build_parser().parse_args(["--no-webcam", "--port", "8444"]))
    try:
        assert system.assistant_app is None
        assert "spoken assistant off: no keys" in capsys.readouterr().out
    finally:
        system.close()


def test_no_assistant_leaves_it_off_even_with_keys():
    _keys_file()
    system = build_system(build_parser().parse_args(["--no-webcam", "--no-assistant"]))
    try:
        assert system.assistant_app is None
    finally:
        system.close()


def test_the_console_and_the_assistant_get_different_ports():
    from salus.console.server import DEFAULT_CONSOLE_PORT
    from salus.hmi.__main__ import DEFAULT_PORT

    assert DEFAULT_CONSOLE_PORT not in (DEFAULT_PORT, DEFAULT_PORT + 1)
