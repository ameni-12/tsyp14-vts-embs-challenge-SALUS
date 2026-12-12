"""Reference receiver rig for the attack tests, built only from the protocol layer.

ReferenceEcu mimics the ADAS ECU contract of the brief, ReferenceGateway the allow-list gateway,
LegitDms an honest DMS. Time is a fake clock advanced by `Rig.sleep`, and every component is
pumped synchronously, so the tests are deterministic. The attack tools never import this module.
"""

import random
import secrets

import can

from cabinguard.protocol.bus import Segment, open_bus, to_message
from cabinguard.protocol.ids import (
    ALERT_S,
    DECEL_CAP_DMS2,
    FAILURE_WINDOW_S,
    MAX_FAILURES,
    NONCE_LIFETIME_S,
    STATUS_TIMEOUT_S,
    VERIFICATION_S,
    AckStatus,
    CanId,
    EventClass,
    Family,
    MrmStatus,
    ReasonCode,
    RequestType,
    SystemState,
)
from cabinguard.protocol.messages import DmsStatus, MrmAck, MrmRequest
from cabinguard.protocol.permit import check_permit, derive_permit
from cabinguard.protocol.sealed import EmergencyInfo, seal
from cabinguard.protocol.secure_frame import FrameError, Receiver, Sender


class FakeClock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _plain(msg: can.Message) -> bool:
    return not (msg.is_extended_id or msg.is_remote_frame or msg.is_error_frame)


class ReferenceEcu:
    def __init__(self, bus, key, clock, *, count_unauthenticated_failures=False, seed=7,
                 check_sequence=True):
        self.check_sequence = check_sequence
        self.brake_on_loss = False  # negative-control switch: a wrong, unsafe design
        self.bus, self.key, self.clock = bus, key, clock
        self.count_unauth = count_unauthenticated_failures
        self.rng = random.Random(seed)
        self.status_rx = Receiver(key, CanId.DMS_STATUS)
        self.req_rx = Receiver(key, CanId.MRM_REQUEST)
        self.ack_tx = Sender(key, CanId.MRM_ACK, trip=1)
        self.drops: dict[str, int] = {}
        self.errors = 0
        self.accepted = 0
        self.braking = False
        self.distrusted = False
        self.failures: list[float] = []
        self.driver_input = False
        self.dms_lost = False
        self._last_status = None
        self._last_unauth_ack = -1e9
        self.reset_event()

    def reset_event(self):
        self.prev_state = SystemState.MONITORING
        self.alert_start = self.verif_start = self.nonce = self.nonce_time = None
        self.sequence_ok = False

    # ---- plumbing
    def pump(self):
        while (msg := self.bus.recv(timeout=0)) is not None:
            try:
                self._handle(msg)
            except Exception:  # noqa: BLE001 - a crash is an observable of the attack tests
                self.errors += 1
        now = self.clock()
        if self._last_status is not None and now - self._last_status > STATUS_TIMEOUT_S \
                and not self.dms_lost:
            self.dms_lost = True
            self.braking = self.braking or self.brake_on_loss
            self._ack(AckStatus.IDLE, ReasonCode.DMS_LOST)

    def oracle(self):
        return {"accepted": self.accepted, "braking": self.braking, "distrusted": self.distrusted,
                "crashed": self.errors > 0, "drops": dict(self.drops), "dms_lost": self.dms_lost}

    def _drop(self, why):
        self.drops[why] = self.drops.get(why, 0) + 1

    def _ack(self, status, reason, mrm=MrmStatus.NONE, nonce=0):
        payload = MrmAck(status, reason, mrm, nonce).pack()
        self.bus.send(to_message(CanId.MRM_ACK, self.ack_tx.seal(payload)))

    def _handle(self, msg):
        if not _plain(msg):
            return self._drop("frame_type")
        if msg.arbitration_id == CanId.DMS_STATUS:
            self._status(bytes(msg.data))
        elif msg.arbitration_id == CanId.MRM_REQUEST:
            self._request(bytes(msg.data))
        else:
            self._drop("unlisted_id")

    # ---- status heartbeat and sequence tracking
    def _status(self, data):
        try:
            payload = self.status_rx.open(data)
            st = DmsStatus.unpack(payload)
        except FrameError as err:
            return self._drop(err.reason.value)
        except ValueError:
            return self._drop("payload")
        now = self.clock()
        if self._last_status is not None and now - self._last_status > STATUS_TIMEOUT_S:
            self.reset_event()
        self._last_status, self.dms_lost = now, False
        state = st.state
        if state == SystemState.ALERT:
            if self.prev_state in (SystemState.SUSPECT, SystemState.ALERT):
                self.alert_start = self.alert_start or now
            else:
                self.alert_start = None
        elif state == SystemState.VERIFICATION:
            if self.verif_start is None:
                self.verif_start = now
                self.sequence_ok = (self.prev_state == SystemState.ALERT and self.alert_start is not None
                                    and now - self.alert_start >= ALERT_S - 1e-6)
                self.nonce, self.nonce_time = self.rng.getrandbits(32), now
                self._ack(AckStatus.NONCE_ISSUED, ReasonCode.OK, nonce=self.nonce)
        elif state < SystemState.VERIFICATION:
            self.alert_start = self.verif_start = None
            self.sequence_ok = False
        self.prev_state = state

    # ---- the stop request
    def _fail(self, reason, authenticated):
        if authenticated or self.count_unauth:
            now = self.clock()
            self.failures = [t for t in self.failures if now - t < FAILURE_WINDOW_S] + [now]
            if len(self.failures) >= MAX_FAILURES:
                self.distrusted = True
        self._ack(AckStatus.REJECTED, reason)

    def _request(self, data):
        try:
            payload = self.req_rx.open(data)
        except FrameError as err:
            self._drop(err.reason.value)
            reason = ReasonCode.BAD_TAG if err.reason.value != "stale" else ReasonCode.STALE
            now = self.clock()
            if self.count_unauth or now - self._last_unauth_ack >= 0.1:
                self._last_unauth_ack = now
                self._fail(reason, authenticated=False)
            return
        try:
            req = MrmRequest.unpack(payload)
        except ValueError:
            return self._drop("payload")
        now = self.clock()
        if self.distrusted:
            return self._ack(AckStatus.DISTRUSTED, ReasonCode.DISTRUSTED)
        if req.request_type != RequestType.MRM_STOP:
            return self._fail(ReasonCode.BAD_PERMIT, True)
        if self.check_sequence and not (self.sequence_ok and self.verif_start is not None
                                        and now - self.verif_start >= VERIFICATION_S - 1e-6):
            return self._fail(ReasonCode.SEQUENCE_NOT_OBSERVED, True)
        if self.nonce is None or now - self.nonce_time > NONCE_LIFETIME_S:
            return self._fail(ReasonCode.NONCE_EXPIRED, True)
        if not check_permit(self.key, req.permit, nonce=self.nonce, request_type=req.request_type,
                            decel_limit_dms2=req.decel_limit_dms2, accel_inhibit=req.accel_inhibit):
            return self._fail(ReasonCode.BAD_PERMIT, True)
        if req.decel_limit_dms2 > DECEL_CAP_DMS2:
            return self._fail(ReasonCode.DECEL_LIMIT, True)
        if self.driver_input:
            return self._fail(ReasonCode.DRIVER_INPUT, True)
        self.nonce = None
        self.accepted += 1
        self.braking = True
        self._ack(AckStatus.ACCEPTED, ReasonCode.OK, MrmStatus.DECELERATING)


class ReferenceGateway:
    """DMS -> chassis allow-list with exact lengths and a token bucket per ID. Holds no keys."""

    def __init__(self, dms_bus, chassis_bus, clock, *, limits=None, burst=10):
        self.dms, self.chassis, self.clock = dms_bus, chassis_bus, clock
        self.limits = limits or {0x0F0: 20.0, 0x1A0: 20.0}
        self.burst = burst
        self.check_length = True
        self.leak_psap_to_chassis = False  # negative-control switch
        self.tokens = {i: float(burst) for i in self.limits}
        self.stamp = clock()
        self.psap: list[bytes] = []
        self.forwarded: dict[int, int] = {}

    def pump(self):
        now = self.clock()
        for i in self.tokens:
            self.tokens[i] = min(float(self.burst), self.tokens[i] + (now - self.stamp) * self.limits[i])
        self.stamp = now
        while (msg := self.dms.recv(timeout=0)) is not None:
            if not _plain(msg):
                continue
            ident, data = msg.arbitration_id, bytes(msg.data)
            if ident == CanId.EMERGENCY_INFO and len(data) == 48:
                self.psap.append(data)  # posted to the emergency centre, never to the chassis
                if self.leak_psap_to_chassis:
                    self.chassis.send(to_message(ident, data))
            elif ident in self.limits and (len(data) == 20 or not self.check_length) \
                    and self.tokens[ident] >= 1:
                self.tokens[ident] -= 1
                self.chassis.send(to_message(ident, data))
                self.forwarded[ident] = self.forwarded.get(ident, 0) + 1
        while (msg := self.chassis.recv(timeout=0)) is not None:  # acks and vehicle state go back
            if _plain(msg) and msg.arbitration_id in (CanId.MRM_ACK, CanId.VEH_STATE) \
                    and len(msg.data) == 20:
                self.dms.send(to_message(msg.arbitration_id, bytes(msg.data)))


class LegitDms:
    def __init__(self, bus, key, psap_key, rig, *, trip=1, confidence=lambda cls, rng: rng.randint(60, 90),
                 seed=3):
        self.bus, self.key, self.psap_key, self.rig = bus, key, psap_key, rig
        self.status_tx = Sender(key, CanId.DMS_STATUS, trip=trip)
        self.req_tx = Sender(key, CanId.MRM_REQUEST, trip=trip)
        self.confidence, self.rng = confidence, random.Random(seed)
        self.cls = "cardiac"

    def status(self, state):
        conf = self.confidence(self.cls, self.rng)
        data = DmsStatus(state, conf, frozenset(Family), 0).pack()
        self.bus.send(to_message(CanId.DMS_STATUS, self.status_tx.seal(data)))

    def hold(self, state, seconds):
        for _ in range(round(seconds / 0.1)):
            self.status(state)
            self.rig.sleep(0.1)

    def nonce(self):
        for msg in self._acks():
            if MrmAck.unpack(bytes(msg.data)[:7]).status == AckStatus.NONCE_ISSUED:
                return MrmAck.unpack(bytes(msg.data)[:7]).nonce
        return None

    def _acks(self):
        out = []
        while (msg := self.bus.recv(timeout=0)) is not None:
            if msg.arbitration_id == CanId.MRM_ACK:
                out.append(msg)
        return out

    def run_event(self, complete=True, cls="cardiac", send_report=False):
        self.cls = cls
        self.rig.ecu.reset_event()
        self.rig.ecu.braking = False
        self.hold(SystemState.MONITORING, 0.3)
        self.hold(SystemState.SUSPECT, 1.0)
        self.hold(SystemState.ALERT, 1.5)
        nonce = None
        for _ in range(25):  # VERIFICATION: 2.5 s, the nonce arrives on the first tick
            self.status(SystemState.VERIFICATION)
            self.rig.sleep(0.1)
            nonce = nonce or self.nonce()
        if complete:
            permit = derive_permit(self.key, nonce=nonce, request_type=RequestType.MRM_STOP,
                                   decel_limit_dms2=20, accel_inhibit=True)
            req = MrmRequest(RequestType.MRM_STOP, 20, True, permit).pack()
            self.bus.send(to_message(CanId.MRM_REQUEST, self.req_tx.seal(req)))
            self.rig.sleep(0.1)
            self.hold(SystemState.DECELERATING, 0.3)
            if send_report:
                info = EmergencyInfo(EventClass.C1_CARDIAC if cls == "cardiac" else EventClass.C2_SEIZURE,
                                     80, frozenset({Family.CARDIAC}), 1_800_000_000, 48.1, 11.5, 0, 7)
                self.bus.send(to_message(CanId.EMERGENCY_INFO, seal(self.psap_key, info)))
                self.rig.sleep(0.1)


class Rig:
    """DMS segment: legit DMS, attacker, gateway. Chassis segment: ECU, gateway, measurement tap."""

    def __init__(self, key, psap_key, **ecu_kw):
        self.clock = FakeClock()
        self.dms_bus = open_bus(Segment.DMS)  # the legit DMS
        self.attacker_bus = open_bus(Segment.DMS)
        self.gw_dms = open_bus(Segment.DMS)
        self.gw_chassis = open_bus(Segment.CHASSIS)
        self.ecu_bus = open_bus(Segment.CHASSIS)
        self.tap = open_bus(Segment.CHASSIS)
        self.ecu = ReferenceEcu(self.ecu_bus, key, self.clock, **ecu_kw)
        self.gateway = ReferenceGateway(self.gw_dms, self.gw_chassis, self.clock)
        self.dms = LegitDms(self.dms_bus, key, psap_key, self)
        self.tap_frames: list[can.Message] = []
        self._tap_buffer = self.tap

    def pump(self):
        for _ in range(3):
            self.gateway.pump()
            self.ecu.pump()

    def sleep(self, seconds):
        self.pump()
        self.clock.t += seconds
        self.pump()

    def close(self):
        for b in (self.dms_bus, self.attacker_bus, self.gw_dms, self.gw_chassis, self.ecu_bus, self.tap):
            b.shutdown()


def new_key():
    return secrets.token_bytes(16)
