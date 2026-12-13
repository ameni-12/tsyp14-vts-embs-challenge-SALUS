"""Putting a key on a board: over the cable only, never echoed, replaced only with BOOT held."""

import logging

import pytest
from boards_cable import Cable

from salus.boards import __main__ as cli
from salus.boards.link import (
    SENSOR_KEY_NAME,
    Board,
    Msg,
    ecu_key_check,
    sensor_key_check,
)
from salus.boards.provision import ProvisionError, provision
from salus.protocol.keys import CAN_KEY_NAME, load_or_create_key, state_dir

KEY = bytes(range(0x40, 0x50))
OLD_KEY = bytes(range(0x60, 0x70))


class Bench:
    """A board that stores a key as the firmware does, and a clock the test owns."""

    def __init__(self, *, kind: Board = Board.ECU, key: bytes | None = None) -> None:
        self.cable = Cable()
        self.port = self.cable.open()
        self.kind, self.key = kind, key
        self.boot_held = False
        self.hold_boot_after_s: float | None = None
        self.fault = self.refused = 0
        self.silent = False
        self.t = 0.0
        self.provision_bodies: list[bytes] = []
        self.said: list[str] = []

    def check(self) -> bytes:
        if self.key is None:
            return bytes(3)
        return ecu_key_check(self.key) if self.kind is Board.ECU else sensor_key_check(self.key)

    def sleep(self, seconds: float) -> None:
        self.t += seconds
        if self.hold_boot_after_s is not None and self.t >= self.hold_boot_after_s:
            self.boot_held = True
        for packet in self.cable.packets():
            if self.silent:
                continue
            self.refused = 0
            if packet[0] == Msg.PROVISION:
                self.provision_bodies.append(packet[1:])
                if len(packet) - 1 != (16 if self.kind is Board.ECU else 32):
                    self.refused = 6
                elif self.key is not None and not self.boot_held:
                    self.refused = 1
                else:
                    self.key = packet[1:]
            elif packet[0] != Msg.HELLO:
                continue
            flags = (self.key is not None) | (self.boot_held << 2)
            self.cable.send(bytes([Msg.INFO, 1, self.kind, flags]) + self.check() + bytes(6)
                            + bytes([self.fault, self.refused]))
        self.cable.settle()

    def provision(self, key: bytes = KEY, kind: Board = Board.ECU, **kwargs):
        return provision(self.port, kind, key, clock=lambda: self.t, sleep=self.sleep,
                         say=self.said.append, **kwargs)


def test_a_new_board_takes_the_key_and_proves_it_with_the_check_value():
    bench = Bench()
    info = bench.provision()
    assert bench.key == KEY and info.provisioned and info.key_check == ecu_key_check(KEY)
    assert bench.provision_bodies == [KEY]


def test_the_sensor_board_takes_its_thirty_two_byte_key():
    bench = Bench(kind=Board.SENSOR)
    key = bytes(range(32))
    assert bench.provision(key, Board.SENSOR).key_check == sensor_key_check(key)
    assert bench.key == key


def test_a_board_that_already_holds_the_key_is_left_alone():
    bench = Bench(key=KEY)
    bench.provision()
    assert bench.provision_bodies == []  # the key did not cross the cable again


def test_replacing_a_key_waits_for_the_boot_button():
    bench = Bench(key=OLD_KEY)
    bench.hold_boot_after_s = 3.0
    bench.provision()
    assert bench.key == KEY and bench.t >= 3.0
    assert bench.provision_bodies == [KEY]  # sent once, and only after BOOT was seen held
    assert any("BOOT" in line for line in bench.said)


def test_replacing_a_key_gives_up_if_nobody_holds_boot():
    bench = Bench(key=OLD_KEY)
    with pytest.raises(ProvisionError, match="BOOT"):
        bench.provision(boot_wait_s=5.0)
    assert bench.key == OLD_KEY and bench.provision_bodies == [] and 5.0 <= bench.t < 7.0


@pytest.mark.parametrize("setup, words", [
    (lambda b: setattr(b, "silent", True), "no answer"),
    (lambda b: setattr(b, "kind", Board.SENSOR), "sensor board"),
    (lambda b: setattr(b, "fault", 1), "SELF_TEST"),
])
def test_a_board_that_should_not_get_the_key_does_not_get_it(setup, words):
    bench = Bench()
    setup(bench)
    with pytest.raises(ProvisionError, match=words):
        bench.provision()
    assert bench.provision_bodies == []


def test_a_key_of_the_wrong_size_never_leaves_the_laptop():
    bench = Bench()
    with pytest.raises(ValueError):
        bench.provision(bytes(32))
    with pytest.raises(ValueError):
        bench.provision(bytes(16), Board.SENSOR)
    assert bench.cable.read() == b""


def test_a_board_that_stored_something_else_is_reported():
    bench = Bench()
    bench.check = lambda: b"\x01\x02\x03"
    with pytest.raises(ProvisionError, match="check value"):
        bench.provision()


def test_the_key_is_never_printed_logged_or_put_in_an_error(caplog, capsys):
    caplog.set_level(logging.DEBUG)
    for bench in (Bench(), Bench(key=OLD_KEY)):
        bench.hold_boot_after_s = 1.0
        bench.provision()
        shown = " ".join(bench.said) + caplog.text + "".join(capsys.readouterr())
        for secret in (KEY, OLD_KEY):
            assert secret.hex() not in shown.lower() and repr(secret)[2:-1] not in shown
    bench = Bench(key=OLD_KEY)
    with pytest.raises(ProvisionError) as failure:
        bench.provision(boot_wait_s=1.0)
    assert KEY.hex() not in str(failure.value) and KEY.hex() not in repr(failure.value.args)


# --- the command ---------------------------------------------------------------------------------

def run_cli(monkeypatch, bench: Bench, argv: list[str]) -> int:
    monkeypatch.setattr(cli, "SerialPort", type("P", (), {"open": lambda path: bench.port}))
    monkeypatch.setattr(cli.time, "sleep", bench.sleep)
    monkeypatch.setattr(cli.time, "monotonic", lambda: bench.t)
    return cli.main(argv)


def test_the_command_provisions_the_ecu_board_with_the_bus_key(monkeypatch, capsys):
    bench = Bench()
    assert run_cli(monkeypatch, bench, ["provision", "ecu", "--port", "/dev/ttyUSB0"]) == 0
    key = load_or_create_key(state_dir() / CAN_KEY_NAME, length=16)
    assert bench.key == key
    out = "".join(capsys.readouterr())
    assert key.hex() not in out and ecu_key_check(key).hex() in out


def test_the_command_creates_and_provisions_the_sensor_key(monkeypatch, capsys):
    bench = Bench(kind=Board.SENSOR)
    assert not (state_dir() / SENSOR_KEY_NAME).exists()
    assert run_cli(monkeypatch, bench, ["provision", "sensor", "--port", "/dev/ttyUSB1"]) == 0
    path = state_dir() / SENSOR_KEY_NAME
    assert bench.key == path.read_bytes() and len(bench.key) == 32
    assert path.stat().st_mode & 0o777 == 0o600
    assert bench.key.hex() not in "".join(capsys.readouterr())


def test_the_command_reports_failure_without_a_traceback(monkeypatch, capsys):
    bench = Bench(kind=Board.SENSOR)
    assert run_cli(monkeypatch, bench, ["provision", "ecu", "--port", "/dev/ttyUSB0"]) == 1
    assert "sensor board" in capsys.readouterr().err
    assert bench.key is None


def test_the_command_shows_what_a_board_says_about_itself(monkeypatch, capsys):
    bench = Bench(key=KEY)
    assert run_cli(monkeypatch, bench, ["info", "--port", "/dev/ttyUSB0"]) == 0
    out = capsys.readouterr().out
    assert "ECU" in out and ecu_key_check(KEY).hex() in out and KEY.hex() not in out


def test_the_test_cable_keeps_real_time_when_the_command_under_test_gets_a_fake_clock(
        monkeypatch):
    """run_cli gives the command a fake clock. The cable's own wait for bytes in flight must
    not use it, or bench.sleep -> cable read -> wait -> bench.sleep recurses (seen in CI)."""
    bench = Bench(key=KEY)
    monkeypatch.setattr(cli.time, "sleep", bench.sleep)
    monkeypatch.setattr(cli.time, "monotonic", lambda: bench.t)
    bench.cable.to_near += 1  # a byte the kernel has not delivered yet
    bench.sleep(0.1)  # must give up after the cable's real timeout, not recurse
