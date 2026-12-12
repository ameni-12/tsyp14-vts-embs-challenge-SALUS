import pytest

from cabinguard.attacks.privacy import sniff_privacy
from cabinguard.protocol.ids import CanId


def _scenarios(rig, opts):
    opts.scenarios = {
        label: (lambda i, label=label: rig.dms.run_event(True, label, send_report=True))
        for label in ("cardiac", "seizure")
    }
    opts.runs = 8


def test_cardiac_and_seizure_runs_cannot_be_told_apart_from_clear_fields(rig, opts):
    _scenarios(rig, opts)
    res = sniff_privacy(rig.attacker_bus, opts)
    assert res.name == "sniff_privacy"
    assert res.held, res.evidence
    assert res.frames_sent == 0  # purely passive
    obs = res.observed
    assert obs["runs_per_class"] == 8
    assert obs["structural_differences"] == []
    assert obs["significant_features"] == []
    assert obs["chassis_0x1A1_frames"] == 0
    assert obs["clear_frames_seen"]["0x1A1"] >= 16  # the sealed reports are on the DMS segment
    assert len(rig.gateway.psap) >= 16  # and went to the emergency centre, not the chassis


def test_a_dms_that_leaks_the_class_through_confidence_is_detected(rig, opts):
    rig.dms.confidence = lambda cls, rng: 90 if cls == "cardiac" else 55
    _scenarios(rig, opts)
    res = sniff_privacy(rig.attacker_bus, opts)
    assert not res.held
    assert any(name.startswith("conf") for name in res.observed["significant_features"])


def test_a_gateway_that_forwards_the_sealed_report_to_the_chassis_is_detected(rig, opts):
    rig.gateway.leak_psap_to_chassis = True
    _scenarios(rig, opts)
    res = sniff_privacy(rig.attacker_bus, opts)
    assert not res.held
    assert res.observed["chassis_0x1A1_frames"] >= 16


def test_privacy_needs_scenarios_or_captures(rig, opts):
    with pytest.raises(ValueError):
        sniff_privacy(rig.attacker_bus, opts)


def test_clear_status_payload_never_carries_the_event_class_field():
    from cabinguard.protocol.messages import DmsStatus
    assert "event" not in " ".join(DmsStatus.__dataclass_fields__)
    assert CanId.EMERGENCY_INFO == 0x1A1
