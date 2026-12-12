"""A scripted ECU board on the far end of a pseudo-terminal, for the bridge's tests.

It speaks the serial protocol of firmware/core/sal_ecu_app.c but decides nothing: the test
says what state it reports. The real firmware logic is exercised in tests/firmware.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "boards"))  # the test cable lives there

from boards_cable import Cable

from cabinguard.boards.link import Decoder, Msg, ecu_key_check, encode

KEY = bytes(range(16))


class FakeBoard:
    def __init__(self, key: bytes = KEY, *, provisioned: bool = True, ack_trip: int = 0) -> None:
        self.cable = Cable()
        self.decoder = Decoder()
        self.board, self.fault, self.refused = 1, 0, 0
        self.provisioned, self.running = provisioned, False
        self.key_check = ecu_key_check(key)
        self.ack_trip, self.status_trip, self.request_trip = ack_trip, 0, 0
        self.refuse_start_with = 0  # a Refused value the next START gets, 0 = accept
        self.silent = False
        self._state = bytes(4)
        self.hellos = 0
        self.starts: list[tuple[int, int, int]] = []
        self.can_in: list[tuple[int, bytes]] = []
        self.vehicle: list[bytes] = []
        self.other: list[bytes] = []

    def send(self, msg: int, body: bytes = b"") -> None:
        self.cable.write(encode(bytes([msg]) + body))

    def info(self) -> None:
        flags = self.provisioned | (self.running << 1)
        self.send(Msg.INFO, bytes([1, self.board, flags]) + self.key_check
                  + self.ack_trip.to_bytes(2, "big") + self.status_trip.to_bytes(2, "big")
                  + self.request_trip.to_bytes(2, "big") + bytes([self.fault, self.refused]))

    def state(self, *, stop: bool = False, cancel: bool = False, dms_lost: bool = False,
              distrusted: bool = False, dms_seen: bool = True, decel: int = 0, mrm: int = 0,
              failures: int = 0) -> None:
        flags = stop | (cancel << 1) | (dms_lost << 2) | (distrusted << 3) | (dms_seen << 4)
        self._state = bytes([flags, decel, mrm, failures])
        self.send(Msg.STATE, self._state)

    def pump(self) -> None:
        """Read what the bridge sent and answer as the firmware would; a running board repeats
        its state, as the firmware does every 20 ms."""
        if self.running and not self.silent:
            self.send(Msg.STATE, self._state)
        for packet in self.decoder.feed(self.cable.read()):
            kind, body = packet[0], packet[1:]
            if kind == Msg.HELLO:
                self.hellos += 1
                if not self.silent:
                    self.refused = 0
                    self.info()
            elif kind == Msg.START:
                trips = tuple(int.from_bytes(body[i:i + 2], "big") for i in (0, 2, 4))
                self.starts.append(trips)
                if self.silent:
                    continue
                self.refused = self.refuse_start_with or (3 if trips[0] <= self.ack_trip else 0)
                if not self.refused:
                    self.ack_trip, self.running = trips[0], True
                    self.status_trip = max(self.status_trip, trips[1])
                    self.request_trip = max(self.request_trip, trips[2])
                self.info()
            elif kind == Msg.CAN_IN:
                self.can_in.append((int.from_bytes(body[:2], "big"), body[2:]))
            elif kind == Msg.VEHICLE:
                self.vehicle.append(body)
            else:
                self.other.append(packet)

    def reboot(self) -> None:
        self.running = False
        self.refused = 0
        self._state = bytes(4)
        self.cable.write(b"ets Jun  8 2016 00:22:57\r\n\r\nrst:0x1 (POWERON_RESET),boot:0x13\r\n")
        self.info()
