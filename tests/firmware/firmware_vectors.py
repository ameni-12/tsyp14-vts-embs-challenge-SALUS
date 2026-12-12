"""Test vectors for the C protocol core, produced by the Python implementation.

Every line is one check the C runner (`firmware/host/test_vectors.c`) replays: MACs, checksums,
sealed frames, receiver verdicts, permits and whole ECU traces (inputs with the exact answers
and state the Python ECU gave). Run as a script to print the vectors.

The C core keeps time in whole milliseconds, the Python ECU in float seconds. A comparison
that lands exactly on a threshold could round either way in floats, so every ECU step is run
on three Python ECUs whose clocks differ by a factor of 1 +/- 1e-9: if they disagree the step
sits on a threshold and is moved one millisecond later. A step they agree on has one right
answer, and the C core must give it.
"""

import copy
import hashlib
import hmac
import random
import sys
from collections.abc import Callable

from cabinguard.protocol.ids import DECEL_CAP_DMS2, CanId, RequestType, SystemState
from cabinguard.protocol.messages import MrmRequest
from cabinguard.protocol.permit import derive_permit
from cabinguard.protocol.secure_frame import (
    FrameError,
    Freshness,
    Receiver,
    Sender,
    aes_cmac,
    crc16_ccitt,
)
from cabinguard.vehicle import ecu as ecu_module
from cabinguard.vehicle.ecu import AdasEcu

KEY = bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c")  # the RFC 4493 example key
OTHER_KEY = bytes(range(16))
S = SystemState
_NEVER = Freshness(0, 0)  # a receiver that has accepted nothing yet
COUNT_NAMES = ("OK", "BAD_TAG", "STALE", "BAD_PERMIT", "NONCE_EXPIRED", "SEQUENCE_NOT_OBSERVED",
               "DRIVER_INPUT", "DECEL_LIMIT", "DISTRUSTED", "DMS_LOST", "status_bad_tag",
               "status_stale", "status_malformed", "frame_type", "dms_lost", "cancelled")
_SCALES = (1.0, 1.0 + 1e-9, 1.0 - 1e-9)


def _hex(data: bytes) -> str:
    return data.hex() if data else "-"


def frame_at(key: bytes, can_id: int, trip: int, counter: int, payload: bytes) -> bytes:
    """A sealed frame carrying exactly this freshness value."""
    return Sender(key, can_id, trip=trip, counter=counter - 1).seal(payload)


# --- primitives --------------------------------------------------------------------------------


def primitive_vectors(rng: random.Random) -> list[str]:
    out = [f"key {KEY.hex()}"]
    for length in (0, 1, 13, 14, 15, 16, 17, 31, 32, 33, 40, 64, 100):
        msg = rng.randbytes(length)
        out.append(f"cmac {_hex(msg)} {aes_cmac(KEY, msg).hex()}")
        out.append(f"crc {_hex(msg)} {crc16_ccitt(msg):04x}")
        out.append(f"sha256 {_hex(msg)} {hashlib.sha256(msg).hexdigest()}")
    for key_len, msg_len in ((1, 0), (16, 20), (32, 50), (64, 64), (65, 130), (100, 3)):
        key, msg = rng.randbytes(key_len), rng.randbytes(msg_len)
        out.append(f"hmac {key.hex()} {_hex(msg)} {hmac.new(key, msg, hashlib.sha256).hexdigest()}")
    for _ in range(40):
        nonce, decel = rng.randrange(1 << 32), rng.randrange(256)
        rtype, inhibit = rng.choice(list(RequestType)), rng.random() < 0.5
        permit = derive_permit(KEY, nonce=nonce, request_type=rtype, decel_limit_dms2=decel,
                               accel_inhibit=inhibit)
        out.append(f"permit {nonce} {int(rtype)} {decel} {int(inhibit)} {permit}")
    return out


def seal_vectors(rng: random.Random) -> list[str]:
    out = []
    for can_id in CanId:
        for _ in range(8):
            trip, before = rng.randrange(1, 0x10000), rng.choice(
                [0, 1, 0xFE, 0xFF, 0xFFFF, 0x10000, 0xFFFFFD, rng.randrange(0xFFFFFF)])
            payload = rng.randbytes(7)
            frame = Sender(KEY, can_id, trip=trip, counter=before).seal(payload)
            out.append(f"seal {int(can_id):03x} {trip} {before} {payload.hex()} {frame.hex()}")
    return out


def _open_line(can_id: int, last: Freshness, frame: bytes, key: bytes = KEY) -> str:
    receiver = Receiver(key, can_id, last=last)
    try:
        receiver.open(frame)
        verdict = "ok"
    except FrameError as exc:
        verdict = exc.reason.value
    return (f"open {int(can_id):03x} {last.trip} {last.counter} {frame.hex()} {verdict} "
            f"{receiver.last.trip} {receiver.last.counter}")


def open_vectors(rng: random.Random) -> list[str]:
    out = []
    can_id = CanId.DMS_STATUS
    lasts = [Freshness(0, 0), Freshness(0, 0xFFFFFF), Freshness(1, 0), Freshness(1, 5),
             Freshness(5, 0xFFFF), Freshness(5, 0x1FFFE), Freshness(255, 70000),
             Freshness(256, 3), Freshness(0x1234, 0x7FFFF), Freshness(0xFFFF, 0xFFFFFE),
             Freshness(7, 0xFFFFFF), Freshness(0xFFFE, 10)]
    for last in lasts:
        trips = {last.trip, last.trip + 1, last.trip - 1, last.trip + 255, last.trip + 256,
                 last.trip + 257, last.trip - 256, 1, 0xFFFF, rng.randrange(1, 0x10000)}
        counters = {last.counter, last.counter + 1, last.counter - 1, last.counter + 0xFFFF,
                    last.counter + 0x10000, last.counter + 0x80000, last.counter + 0x90000,
                    last.counter - 0x10000, last.counter - 0x30000, 1, 0xFFFF, 0x10000,
                    0xFFFFFF, rng.randrange(1, 0x1000000)}
        for trip in sorted(t for t in trips if 1 <= t <= 0xFFFF):
            for counter in sorted(c for c in counters if 1 <= c <= 0xFFFFFF):
                frame = frame_at(KEY, can_id, trip, counter, rng.randbytes(7))
                out.append(_open_line(can_id, last, frame))
    last = Freshness(3, 100)
    good = frame_at(KEY, can_id, 3, 101, bytes(7))
    for bit in range(0, 160, 7):  # one flipped bit anywhere
        bad = bytearray(good)
        bad[bit // 8] ^= 1 << (bit % 8)
        out.append(_open_line(can_id, last, bytes(bad)))
    for length in (0, 1, 19, 21, 64):
        out.append(_open_line(can_id, last, (good * 4)[:length]) if length else
                   f"open {int(can_id):03x} 3 100 - length 3 100")
    out.append(_open_line(CanId.MRM_REQUEST, last, good))  # sealed for another CAN ID
    out.append(_open_line(can_id, last, frame_at(OTHER_KEY, can_id, 3, 101, bytes(7))))
    return out


# --- ECU traces --------------------------------------------------------------------------------


class Trace:
    """Three Python ECUs in step; records each input with the answer and state they agree on."""

    def __init__(self, lines: list[str], rng: random.Random, *, ack_trip: int = 1,
                 status_last: Freshness = _NEVER,
                 request_last: Freshness = _NEVER, dms_trip: int = 1) -> None:
        self.lines = lines
        self.rng = rng
        self.t_ms = rng.randrange(1_000_000, 2_000_000)
        self._now = [0.0, 0.0, 0.0]
        self.ecus = [
            AdasEcu(KEY, trip=ack_trip, clock=lambda i=i: self._now[i],
                    status_rx=Receiver(KEY, CanId.DMS_STATUS, last=status_last),
                    request_rx=Receiver(KEY, CanId.MRM_REQUEST, last=request_last))
            for i in range(3)]
        self.nonces = [rng.randrange(1, 1 << 32) for _ in range(64)]
        self._issued = 0
        self._nonce_used = False
        self.status_tx = Sender(KEY, CanId.DMS_STATUS, trip=dms_trip)
        self.request_tx = Sender(KEY, CanId.MRM_REQUEST, trip=dms_trip)
        self.veh = {"speed_c": 7200, "accel": 13, "brake": 0, "steer": 0}
        self.wire: list[tuple[int, bytes]] = []
        lines.append(f"ecu_new {ack_trip} {status_last.trip} {status_last.counter} "
                     f"{request_last.trip} {request_last.counter}")
        lines.append("rng " + " ".join(str(n) for n in self.nonces))

    # the Python ECU draws `secrets.randbelow(0xFFFFFFFF) + 1`
    def randbelow(self, _bound: int) -> int:
        self._nonce_used = True
        return self.nonces[self._issued] - 1

    def _step(self, describe: Callable[[int], str], call: Callable[[AdasEcu], list]) -> list:
        saved = ecu_module.secrets
        ecu_module.secrets = self
        try:
            for _ in range(8):
                trial = copy.deepcopy(self.ecus)
                self._nonce_used = False
                results = []
                for i, ecu in enumerate(trial):
                    self._now[i] = self.t_ms / 1000 * _SCALES[i]
                    frames = call(ecu)
                    results.append((frames, self._state(ecu)))
                if results[0] == results[1] == results[2]:
                    break
                self.t_ms += 1  # on a threshold: move the step
            else:
                raise AssertionError("could not move the step off a timing threshold")
        finally:
            ecu_module.secrets = saved
        self.ecus = trial
        if self._nonce_used:
            self._issued += 1
        frames, state = results[0]
        assert len(frames) <= 1 and all(can_id == CanId.MRM_ACK for can_id, _ in frames)
        self.lines.append(describe(self.t_ms))
        self.lines.append("out " + (_hex(frames[0][1]) if frames else "-"))
        self.lines.append("state " + " ".join(str(v) for v in state))
        return frames

    @staticmethod
    def _state(ecu: AdasEcu) -> tuple:
        command = ecu.command
        return (int(ecu.mrm_status), int(command.active), round(command.decel_ms2 * 10),
                int(ecu.distrusted), int(ecu.dms_lost), ecu.failure_count, int(ecu.dms_seen))

    # --- inputs ---

    def advance(self, ms: int) -> None:
        self.t_ms += ms

    def frame(self, can_id: int, data: bytes) -> list:
        self.wire.append((int(can_id), data))
        return self._step(lambda t: f"frame {t} {int(can_id):03x} {_hex(data)}",
                          lambda ecu: ecu.on_frame(can_id, data))

    def tick(self) -> list:
        return self._step(lambda t: f"tick {t}", lambda ecu: ecu.tick())

    def vehicle(self, *, cancel: bool = False, **changes: int) -> list:
        self.veh.update(changes)
        v = dict(self.veh)
        return self._step(
            lambda t: (f"veh {t} {v['speed_c']} {v['accel']} {v['brake']} {v['steer']} "
                       f"{int(cancel)}"),
            lambda ecu: ecu.on_vehicle(speed_kmh=v["speed_c"] / 100, accel_pct=v["accel"],
                                       brake_pct=v["brake"], steering_deg=v["steer"] / 10,
                                       cancel=cancel))

    # --- an honest DMS ---

    def status(self, state: int, confidence: int = 0) -> bytes:
        return self.status_tx.seal(bytes([int(state), confidence, 0x0F, 0, 0, 0, 0]))

    def request(self, nonce: int, *, decel: int = DECEL_CAP_DMS2, inhibit: bool = True,
                permit: int | None = None) -> bytes:
        if permit is None:
            permit = derive_permit(KEY, nonce=nonce, request_type=RequestType.MRM_STOP,
                                   decel_limit_dms2=decel, accel_inhibit=inhibit)
        self.last_request = MrmRequest(RequestType.MRM_STOP, decel, inhibit, permit).pack()
        return self.request_tx.seal(self.last_request)

    def repeat_request(self) -> list:
        """What an honest DMS does until it hears the answer: the same payload, sealed anew."""
        return self.frame(CanId.MRM_REQUEST, self.request_tx.seal(self.last_request))

    def run(self, ms: int, state: int | None = None) -> None:
        """Let time pass in 10 ms steps: ticks, vehicle samples, a status every 100 ms."""
        for i in range(ms // 10):
            if state is not None and i % 10 == 0:
                self.frame(CanId.DMS_STATUS, self.status(state))
            self.advance(10)
            self.tick()
            if i % 2 == 0:
                self.vehicle()

    def warn(self, alert_ms: int = 1500, verification_ms: int = 2500) -> int:
        self.run(300, S.MONITORING)
        self.run(alert_ms, S.ALERT)
        self.run(verification_ms, S.VERIFICATION)
        return self.nonces[self._issued - 1]

    def finish(self) -> None:
        counts = self.ecus[0].counts
        self.lines.append("counts " + " ".join(str(counts[name]) for name in COUNT_NAMES))


def _scripted(lines: list[str], rng: random.Random) -> None:
    t = Trace(lines, rng)  # an accepted stop, down to standstill, with the request repeated
    nonce = t.warn()
    request = t.request(nonce)
    t.frame(CanId.MRM_REQUEST, request)
    t.run(200, S.MRM_REQUESTED)
    t.repeat_request()
    t.frame(CanId.MRM_REQUEST, request)  # the recorded frame itself is a replay
    for speed in range(7000, -1, -500):
        t.vehicle(speed_c=speed)
        t.run(100, S.DECELERATING)
    t.vehicle(speed_c=4)
    t.run(500, S.STOPPED)
    t.finish()

    for kwargs in ({"permit": 0x12345678}, {"decel": 26}, {"decel": 0}, {"inhibit": False}):
        t = Trace(lines, rng)  # one wrong field in an authentic request
        nonce = t.warn()
        t.frame(CanId.MRM_REQUEST, t.request(nonce, **kwargs))
        t.run(300, S.MRM_REQUESTED)
        t.repeat_request()  # answered again, counted once
        t.finish()

    t = Trace(lines, rng)  # statuses sent after VERIFICATION must not pad a short one out
    nonce = t.warn(1500, 2000)
    t.run(600, S.MRM_REQUESTED)
    t.frame(CanId.MRM_REQUEST, t.request(nonce))
    t.finish()

    t = Trace(lines, rng)  # ... and a full one stays full however late the request comes
    nonce = t.warn()
    t.run(900, S.MRM_REQUESTED)
    t.frame(CanId.MRM_REQUEST, t.request(nonce))
    t.finish()

    for alert_ms, verification_ms in ((1200, 2500), (1500, 2200), (1300, 2300), (0, 2500)):
        t = Trace(lines, rng)  # warnings that are too short, just long enough, or absent
        nonce = t.warn(alert_ms, verification_ms)
        t.frame(CanId.MRM_REQUEST, t.request(nonce))
        t.run(300, S.MRM_REQUESTED)
        t.finish()

    t = Trace(lines, rng)  # nonce expired, then three failures and the latch
    nonce = t.warn()
    t.run(1700, S.VERIFICATION)
    t.frame(CanId.MRM_REQUEST, t.request(nonce))
    for _ in range(3):
        nonce = t.warn()
        t.frame(CanId.MRM_REQUEST, t.request(nonce, permit=1))
    nonce = t.warn()
    t.frame(CanId.MRM_REQUEST, t.request(nonce))
    t.finish()

    for changes in ({"brake": 6}, {"accel": 30}, {"steer": 60}, {"brake": 4, "steer": 45}):
        t = Trace(lines, rng)  # the driver acts just before the request
        nonce = t.warn()
        t.vehicle(**changes)
        t.advance(10)
        t.frame(CanId.MRM_REQUEST, t.request(nonce))
        t.run(1200, S.MRM_REQUESTED)
        t.finish()

    for quiet_ms in (940, 1050):  # a driver input still counts 0.95 s later, not 1.05 s later
        t = Trace(lines, rng)
        nonce = t.warn()
        t.vehicle(brake=6)
        t.advance(10)
        t.vehicle(brake=0)
        t.run(quiet_ms, S.VERIFICATION)
        t.frame(CanId.MRM_REQUEST, t.request(nonce))
        t.finish()

    t = Trace(lines, rng)  # three refused requests during a stop: distrusted, still stopping
    nonce = t.warn()
    t.frame(CanId.MRM_REQUEST, t.request(nonce))
    for decel in (11, 12, 13):
        t.run(200, S.DECELERATING)
        t.frame(CanId.MRM_REQUEST, t.request(nonce, decel=decel))
    t.run(300, S.DECELERATING)
    t.vehicle(speed_c=0)
    t.run(300, S.STOPPED)
    t.finish()

    for pause_ms in (24_000, 26_000):  # three failures inside a minute latch; spread out, not
        t = Trace(lines, rng)
        for _ in range(3):
            nonce = t.warn()
            t.frame(CanId.MRM_REQUEST, t.request(nonce, permit=7))
            t.advance(pause_ms)
            t.tick()
        t.finish()

    t = Trace(lines, rng)  # statuses this ECU cannot parse are not a heartbeat
    t.run(300, S.MONITORING)
    for _ in range(6):
        t.frame(CanId.DMS_STATUS, t.status(9))
        t.advance(100)
        t.tick()
    t.finish()

    t = Trace(lines, rng)  # forged, replayed and malformed frames around a genuine stop
    nonce = t.warn()
    forged = bytearray(t.request(nonce))
    forged[15] ^= 0x40
    t.frame(CanId.MRM_REQUEST, bytes(forged))
    t.frame(CanId.DMS_STATUS, frame_at(OTHER_KEY, CanId.DMS_STATUS, 1, 9999, bytes(7)))
    t.frame(CanId.DMS_STATUS, t.wire[5][1])
    t.frame(CanId.MRM_REQUEST, bytes(20))
    t.frame(CanId.MRM_REQUEST, bytes(19))
    t.frame(CanId.VEH_STATE, bytes(20))
    request = t.request(nonce)
    t.frame(CanId.MRM_REQUEST, request)
    t.run(300, S.DECELERATING)
    t.vehicle(cancel=True)  # the driver takes over
    t.run(500, S.DECELERATING)
    t.repeat_request()  # must not restart the stop
    t.frame(CanId.MRM_REQUEST, request)
    t.run(2000, S.MONITORING)
    t.finish()

    t = Trace(lines, rng)  # the DMS falls silent during the warning, then during a stop
    t.run(300, S.MONITORING)
    t.run(1500, S.ALERT)
    t.run(1000, S.VERIFICATION)
    t.run(800)
    nonce = t.warn()
    t.frame(CanId.MRM_REQUEST, t.request(nonce))
    t.run(900)
    t.vehicle(speed_c=0)
    t.run(300)
    t.finish()

    t = Trace(lines, rng)  # authentic frames this ECU cannot parse
    t.run(300, S.MONITORING)
    t.frame(CanId.DMS_STATUS, t.status(9))
    t.frame(CanId.DMS_STATUS, t.status(S.ALERT, confidence=101))
    nonce = t.warn()
    for payload in (bytes([1, 25, 2, 0, 0, 0, 1]), bytes([5, 25, 1, 0, 0, 0, 1]),
                    bytes([0, 25, 1, 0, 0, 0, 1])):
        t.frame(CanId.MRM_REQUEST, t.request_tx.seal(payload))
    t.finish()

    # a restarted ECU that remembers trip 4: trip 4 recordings are stale, trip 5 is accepted
    t = Trace(lines, rng, ack_trip=9, status_last=Freshness(4, 0xFFFFFF),
              request_last=Freshness(4, 0xFFFFFF), dms_trip=4)
    t.run(500, S.MONITORING)
    t.status_tx = Sender(KEY, CanId.DMS_STATUS, trip=5)
    t.request_tx = Sender(KEY, CanId.MRM_REQUEST, trip=5)
    nonce = t.warn()
    t.frame(CanId.MRM_REQUEST, t.request(nonce))
    t.run(300, S.DECELERATING)
    t.finish()


def _noise(t: Trace, rng: random.Random) -> None:
    """One event an honest DMS would not cause: a replay, a damaged frame, a driver input."""
    roll = rng.random()
    if roll < 0.3 and t.wire:
        t.frame(*rng.choice(t.wire))
    elif roll < 0.6 and t.wire:
        can_id, data = rng.choice(t.wire)
        bad = bytearray(data or bytes(20))
        bad[rng.randrange(len(bad))] ^= 1 << rng.randrange(8)
        t.frame(can_id, bytes(bad[:rng.choice([20, 20, 20, 12])]))
    elif roll < 0.9:
        t.vehicle(accel=rng.choice([13, 13, 13, 14, 20]), steer=rng.choice([0, 0, 5, 10, 20]))
    else:
        t.frame(CanId.DMS_STATUS, frame_at(OTHER_KEY, CanId.DMS_STATUS, 1,
                                           rng.randrange(1, 1 << 24), rng.randbytes(7)))


def _jittery(t: Trace, rng: random.Random, ms: int, state: int | None, noise: float) -> None:
    """Like Trace.run, with uneven step lengths and noise events mixed in."""
    elapsed, next_status = 0, 0
    while elapsed < ms:
        if state is not None and elapsed >= next_status:
            t.frame(CanId.DMS_STATUS, t.status(state))
            next_status += 100
        step = rng.choice([7, 9, 10, 10, 10, 11, 13, 20])
        t.advance(step)
        elapsed += step
        t.tick()
        if rng.random() < 0.4:
            t.vehicle()
        if rng.random() < noise:
            _noise(t, rng)


def _random_trace(lines: list[str], rng: random.Random) -> None:
    """A few stop attempts on one ECU: mostly an honest DMS, with one thing wrong now and then."""
    t = Trace(lines, rng)
    noise = rng.choice([0.0, 0.02, 0.05])
    for _ in range(rng.randrange(1, 4)):
        t.vehicle(speed_c=7200, accel=13, brake=0, steer=0)
        _jittery(t, rng, 1200, S.MONITORING, noise)  # long enough to forget earlier inputs
        _jittery(t, rng, rng.choice([1500, 1500, 1500, 1500, 1310, 1250, 900]), S.ALERT, noise)
        _jittery(t, rng, rng.choice([2500, 2500, 2500, 2500, 2310, 2250, 3950, 4100]),
                 S.VERIFICATION, noise)
        nonce = t.nonces[t._issued - 1] if t._issued else 1
        if rng.random() < 0.15:
            t.vehicle(**rng.choice([{"brake": 5}, {"brake": 4}, {"accel": 23}, {"accel": 22},
                                    {"steer": 50}, {"steer": 45}]))
        kwargs = rng.choice([{}, {}, {}, {}, {}, {"permit": rng.randrange(1 << 32)},
                             {"decel": 26}, {"decel": 10}, {"decel": 1}, {"inhibit": False}])
        request = t.request(nonce if rng.random() < 0.92 else rng.randrange(1, 1 << 32), **kwargs)
        if rng.random() < 0.3:  # the request comes a little after the state change
            _jittery(t, rng, rng.choice([100, 300, 600]), S.MRM_REQUESTED, noise)
        t.frame(CanId.MRM_REQUEST, request)
        ending = rng.choice(["stop", "stop", "cancel", "silence", "repeat"])
        _jittery(t, rng, 300, S.MRM_REQUESTED, noise)
        if ending == "repeat":
            t.repeat_request()
        if ending == "silence":
            _jittery(t, rng, rng.choice([250, 320, 900]), None, noise)
        if ending == "cancel":
            t.vehicle(cancel=True)
            _jittery(t, rng, rng.choice([500, 2100]), S.DECELERATING, noise)
            t.repeat_request()
        for speed in (3000, 6, 5, 0):
            t.vehicle(speed_c=speed)
            _jittery(t, rng, 150, S.DECELERATING, noise)
        _jittery(t, rng, 400, S.STOPPED, 0.0)
    t.finish()


def ecu_vectors(rng: random.Random, *, random_traces: int = 10) -> list[str]:
    lines: list[str] = []
    for trace in (_scripted, *[_random_trace] * random_traces):
        trace(lines, rng)
    return lines


def all_vectors(seed: int = 20261212) -> list[str]:
    rng = random.Random(seed)
    return [*primitive_vectors(rng), *seal_vectors(rng), *open_vectors(rng), *ecu_vectors(rng)]


if __name__ == "__main__":
    sys.stdout.write("\n".join(all_vectors()) + "\n")
