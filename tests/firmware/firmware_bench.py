"""A bench for the firmware running on the host: the simulator process on one pseudo-terminal,
the laptop code on another, and a relay between them where a test can lose, add or replay bytes.

The simulators run the same sal_ecu_app.c / sal_sensor_app.c as the boards, in real time.
"""

import os
import select
import signal
import subprocess
import threading
import time
from pathlib import Path

from boards_cable import Cable


class Wire:
    """laptop_path <-> relay <-> board_path."""

    def __init__(self) -> None:
        self._laptop, self._board = Cable(), Cable()
        self.laptop_path, self.board_path = self._laptop.path, self._board.path
        self.lose_every: int | None = None  # drop every n-th byte, both ways
        self.to_laptop_log = bytearray()  # everything the board sent
        self.lost = 0
        self._count = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._relay, daemon=True)
        self._thread.start()

    def _relay(self) -> None:
        ends = {self._laptop.far: self._board.far, self._board.far: self._laptop.far}
        while not self._stop.is_set():
            ready, _, _ = select.select(list(ends), [], [], 0.01)
            for fd in ready:
                try:
                    data = os.read(fd, 4096)
                except OSError:
                    continue
                if fd == self._board.far:
                    self.to_laptop_log += data
                if self.lose_every:
                    kept = bytearray()
                    for byte in data:
                        self._count += 1
                        if self._count % self.lose_every:
                            kept.append(byte)
                        else:
                            self.lost += 1
                    data = bytes(kept)
                try:
                    os.write(ends[fd], data)
                except OSError:
                    pass

    def to_board(self, data: bytes) -> None:
        """Bytes put on the line by someone other than the laptop code."""
        os.write(self._board.far, data)

    def to_laptop(self, data: bytes) -> None:
        os.write(self._laptop.far, data)

    def close(self) -> None:
        self._stop.set()
        self._thread.join(2.0)
        self._laptop.close()
        self._board.close()


class Simulator:
    """One simulated board: `program` is ecu_sim or sensor_sim; `storage` stands for its flash."""

    def __init__(self, program: Path, wire: Wire, storage: Path) -> None:
        self._argv = [str(program), wire.board_path, str(storage)]
        self.proc: subprocess.Popen | None = None
        self.power_on()

    def power_on(self) -> None:
        self.proc = subprocess.Popen(
            self._argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env={**os.environ, "SALUS_SIM_VERBOSE": "1", "ASAN_OPTIONS": "detect_leaks=0"})
        time.sleep(0.1)  # it opens its port and announces itself
        assert self.proc.poll() is None, self.proc.stderr.read()

    def power_off(self) -> str:
        """Stop the board; returns what it printed. Fails the test if a sanitizer fired."""
        self.proc.send_signal(signal.SIGTERM)
        out, err = self.proc.communicate(timeout=5)
        assert self.proc.returncode == 0 and "ERROR" not in err, err
        return out

    def press_button(self) -> None:
        self.proc.send_signal(signal.SIGUSR1)  # ECU: the cancel button, held 300 ms

    def hold_boot(self) -> None:
        self.proc.send_signal(signal.SIGUSR2)  # BOOT held for 3 s
