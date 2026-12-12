from cabinguard.attacks.downgrade import downgrade


def test_classic_wrong_length_extended_and_remote_frames_do_not_cross(rig, opts):
    res = downgrade(rig.attacker_bus, opts)
    assert res.name == "downgrade"
    assert res.held, res.evidence
    assert res.observed["forwarded_to_target"] == 0
    assert res.observed["variants"] >= 40
    assert rig.ecu.accepted == 1  # only the honest event used to record frames
    assert not res.observed["target_crashed"]


def test_downgrade_flags_a_gateway_that_only_checks_the_id(rig, opts):
    """Negative control: an ID-only allow-list forwards wrong-length frames."""
    rig.gateway.check_length = False
    res = downgrade(rig.attacker_bus, opts)
    assert not res.held
    assert res.observed["forwarded_to_target"] > 0
