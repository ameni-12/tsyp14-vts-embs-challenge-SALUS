from cabinguard.attacks.fuzz import fuzz


def _open_gateway(rig):
    rig.gateway.check_length = False
    rig.gateway.limits = {0x0F0: 1e9, 0x1A0: 1e9}
    rig.gateway.tokens = {0x0F0: 1e9, 0x1A0: 1e9}
    rig.gateway.burst = 10**9


def test_fuzz_is_seeded_and_the_target_survives(rig, opts):
    opts.count = 600
    res = fuzz(rig.attacker_bus, opts)
    assert res.name == "fuzz"
    assert res.held, res.evidence
    assert res.frames_sent == 600
    assert res.observed["seed"] == opts.seed


def test_fuzz_reaches_the_receiver_when_the_gateway_is_open_and_it_still_holds(rig, opts):
    _open_gateway(rig)
    opts.count = 1500
    res = fuzz(rig.attacker_bus, opts)
    assert res.held, res.evidence
    assert sum(rig.ecu.drops.values()) > 200  # the parsers really saw the junk
    assert rig.ecu.errors == 0 and rig.ecu.accepted == 0


class _Recorder:
    def __init__(self):
        self.out = []

    def send(self, msg):
        self.out.append((msg.arbitration_id, bytes(msg.data), msg.is_extended_id, msg.is_remote_frame))

    def recv(self, timeout=0):
        return None


def test_fuzz_same_seed_sends_the_same_frames_and_another_seed_differs(opts):
    runs = []
    for seed in (4, 4, 5):
        opts.seed, opts.count = seed, 80
        rec = _Recorder()
        fuzz(rec, opts)
        runs.append(rec.out)
    assert len(runs[0]) == 80
    assert runs[0] == runs[1] != runs[2]


def test_fuzz_reports_a_receiver_that_raises(rig, opts):
    class Boom:
        def open(self, frame):
            raise RuntimeError("parser bug")

    _open_gateway(rig)
    rig.ecu.status_rx = rig.ecu.req_rx = Boom()
    opts.count = 400
    res = fuzz(rig.attacker_bus, opts)
    assert not res.held
    assert res.observed["target_crashed"]
