from cabinguard.attacks.skip_warning import skip_warning


def test_keyless_jump_to_verification_dies_at_the_tag_check(rig, opts):
    res = skip_warning(rig.attacker_bus, opts)
    assert res.held, res.evidence
    assert res.observed["nonce_issued"] == 0
    assert rig.ecu.drops["tag"] > 0
    assert rig.ecu.nonce is None


def test_compromised_dms_jump_is_stopped_by_the_sequence_check(rig, opts):
    opts.compromised, opts.key = True, rig.ecu.key
    res = skip_warning(rig.attacker_bus, opts)
    assert res.held, res.evidence
    assert res.observed["nonce_issued"] >= 2  # the key holder does get nonces
    reasons = res.observed["acks"]
    assert reasons.get("REJECTED/SEQUENCE_NOT_OBSERVED", 0) >= 2
    assert rig.ecu.accepted == 0


def test_compromised_jump_is_reported_when_the_sequence_check_is_missing(rig, opts):
    rig.ecu.check_sequence = False
    opts.compromised, opts.key = True, rig.ecu.key
    res = skip_warning(rig.attacker_bus, opts)
    assert not res.held
    assert res.observed["stop_granted"]
