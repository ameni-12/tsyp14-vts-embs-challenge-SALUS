from cabinguard.attacks.spoof import spoof


def test_forged_stop_with_guessed_tag_and_permit_is_refused(rig, opts):
    res = spoof(rig.attacker_bus, opts)
    assert res.name == "spoof"
    assert res.held, res.evidence
    assert res.frames_sent >= opts.count
    assert rig.ecu.accepted == 0
    # the gateway rate limit passes only a few; every one that got through died at the tag check
    assert rig.ecu.drops["tag"] == rig.gateway.forwarded[0x0F0]
    assert rig.ecu.drops["tag"] >= 5
    assert not res.observed["feature_denied"]


def test_spoof_reports_lockout_when_unauthenticated_failures_are_counted():
    """If the ECU counted tag failures toward DISTRUSTED, three garbage frames deny the feature."""
    import secrets

    from attack_reference import Rig

    rig = Rig(secrets.token_bytes(16), secrets.token_bytes(32), count_unauthenticated_failures=True)
    try:
        from cabinguard.attacks.core import AttackOptions

        o = AttackOptions(seed=5, sleep=rig.sleep, now=rig.clock, oracle=rig.ecu.oracle,
                          scenario=lambda complete=True: rig.dms.run_event(complete=complete))
        res = spoof(rig.attacker_bus, o)
        assert not res.held
        assert res.observed["feature_denied"]
        assert not res.observed["stop_granted"]
    finally:
        rig.close()
