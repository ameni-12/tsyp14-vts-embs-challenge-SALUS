from cabinguard.attacks.permit_guess import permit_guess
from cabinguard.protocol.ids import MAX_FAILURES


def test_wrong_permits_are_allowed_only_up_to_the_lockout(rig, opts):
    opts.compromised, opts.key = True, rig.ecu.key  # frame sealing available, permit guessed
    res = permit_guess(rig.attacker_bus, opts)
    assert res.held, res.evidence
    assert res.observed["tries_allowed"] == MAX_FAILURES
    assert res.observed["locked_after"] == MAX_FAILURES
    assert res.observed["success_probability"] < 1e-8
    assert rig.ecu.distrusted and rig.ecu.accepted == 0


def test_keyless_guesses_never_reach_the_permit_check(rig, opts):
    res = permit_guess(rig.attacker_bus, opts)
    assert res.held, res.evidence
    assert res.observed["tries_allowed"] == 0
    assert res.observed["reached_permit_check"] == 0
    assert not rig.ecu.distrusted


def test_permit_guess_reports_a_missing_lockout(rig, opts):
    """Negative control: a failure counter that never trips lets the attacker keep guessing."""
    import attack_reference
    attack_reference.MAX_FAILURES = 10_000
    try:
        opts.compromised, opts.key = True, rig.ecu.key
        res = permit_guess(rig.attacker_bus, opts)
    finally:
        attack_reference.MAX_FAILURES = MAX_FAILURES
    assert not res.held
    assert res.observed["tries_allowed"] > MAX_FAILURES
