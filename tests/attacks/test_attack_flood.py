import pytest

from cabinguard.attacks.flood import flood


def test_flood_is_capped_at_the_gateway_and_unlisted_ids_never_cross(rig, opts):
    opts.rate_fps, opts.duration_s = 2000, 1.0
    res = flood(rig.attacker_bus, opts)
    assert res.name == "flood"
    assert res.held, res.evidence
    assert res.frames_sent >= 2000
    fwd = res.observed["forwarded"]
    assert 0 < fwd["0x0F0"] <= 20 * 1.0 + opts.burst_allowance
    assert 0 < fwd["0x1A0"] <= 20 * 1.0 + opts.burst_allowance
    for ident in ("0x123", "0x7FF", "0x1A1", "0x0F1", "0x2A0"):
        assert fwd.get(ident, 0) == 0
    assert rig.ecu.accepted == 0


def test_flood_reports_a_gateway_that_forwards_everything(rig, opts):
    """Negative control: a gateway with no rate limit and no allow-list is flagged."""
    gw = rig.gateway
    gw.limits = {i: 1e9 for i in (0x0F0, 0x1A0)}
    gw.tokens = {i: 1e9 for i in gw.limits}
    gw.burst = 10**9
    opts.rate_fps, opts.duration_s = 1000, 0.5
    res = flood(rig.attacker_bus, opts)
    assert not res.held
    assert res.observed["forwarded"]["0x0F0"] > 50


def test_flood_refuses_rates_that_could_hurt_the_host(rig, opts):
    opts.rate_fps = 10**7
    with pytest.raises(ValueError):
        flood(rig.attacker_bus, opts)
