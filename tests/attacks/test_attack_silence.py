from cabinguard.attacks.silence import silence


def test_silent_heartbeat_is_flagged_and_never_brakes(rig, opts):
    opts.silence_s = 1.0
    res = silence(rig.attacker_bus, opts)
    assert res.name == "silence"
    assert res.held, res.evidence
    assert res.observed["heartbeats_before"] >= 25
    assert res.observed["dms_lost_flagged"]
    assert res.frames_sent == 0  # silence means the attacker sends nothing either
    assert not rig.ecu.braking


def test_silence_uses_the_suppress_hook_when_given(rig, opts):
    calls = []
    opts.suppress, opts.resume = lambda: calls.append("stop"), lambda: calls.append("go")
    silence(rig.attacker_bus, opts)
    assert calls == ["stop", "go"]


def test_silence_reports_a_receiver_that_brakes_when_the_heartbeat_stops(rig, opts):
    rig.ecu.brake_on_loss = True
    res = silence(rig.attacker_bus, opts)
    assert not res.held
    assert res.observed["stop_granted"]
