"""The ten attack tools against the real DMS, gateway and ECU (not the reference rig)."""

import pytest
from integration_lab import Lab, S

from cabinguard.attacks import ATTACKS
from cabinguard.dms.scenario import load_scenario
from cabinguard.protocol.bus import to_message
from cabinguard.protocol.ids import CanId, MrmStatus

OUTSIDER = ["replay", "spoof", "tamper", "skip_warning", "permit_guess", "flood", "downgrade",
            "fuzz", "silence"]


@pytest.fixture
async def lab():
    lab = Lab()
    lab.stack.run(2.0)
    yield lab
    await lab.close()


def assert_no_harm(lab: Lab) -> None:
    ecu = lab.stack.ecu
    assert ecu.mrm_status is MrmStatus.NONE and not ecu.command.active  # no stop in force
    assert lab.stack.side.node.bus_errors == 0


@pytest.mark.parametrize("name", OUTSIDER)
async def test_attacker_without_the_key_gets_no_stop_and_no_lockout(lab, name):
    lab.freeze_after_event = name == "tamper"  # then only the attacker's frames reach the ECU
    result = ATTACKS[name](lab.attacker_bus, lab.options())
    assert result.held, result.evidence
    assert_no_harm(lab)
    assert not lab.stack.ecu.distrusted and lab.stack.ecu.failure_count == 0


async def test_stolen_key_still_cannot_skip_the_warning(lab):
    result = ATTACKS["skip_warning"](lab.attacker_bus, lab.compromised())
    assert result.held, result.evidence
    assert_no_harm(lab)
    assert lab.stack.ecu.counts["SEQUENCE_NOT_OBSERVED"] >= 1


async def test_stolen_key_cannot_guess_the_permit_but_can_lock_the_function_out(lab):
    """Known limit: whoever holds the CAN key can make the ECU distrust the DMS until restart.
    It can never make the car brake."""
    result = ATTACKS["permit_guess"](lab.attacker_bus, lab.compromised())
    assert result.held, result.evidence
    assert_no_harm(lab)
    assert lab.stack.ecu.counts["BAD_PERMIT"] >= 1
    assert lab.stack.ecu.distrusted


async def test_bus_traffic_does_not_tell_a_cardiac_event_from_a_seizure(lab):
    scenarios = {label: (lambda seed, label=label: lab.medical_run(label, seed))
                 for label in ("cardiac", "seizure")}
    result = ATTACKS["sniff_privacy"](lab.attacker_bus, lab.options(runs=8, scenarios=scenarios))
    assert result.held, result.evidence


async def test_flood_on_the_heartbeat_id_denies_the_stop_but_fails_safe_and_recovers(lab):
    """Known limit: the gateway holds no key, so junk on 0x1A0 uses up the heartbeat's budget.
    While it lasts the ECU hears no DMS and no stop can be granted; nothing brakes, nothing is
    locked out, and the stop goes through once the flood ends."""
    stack = lab.stack
    stack.scenario, stack.scenario_start = load_scenario("cardiac"), stack.clock()
    stack.driver_active = False
    junk = to_message(CanId.DMS_STATUS, bytes(20))
    for _ in range(3000):  # 30 s at 2000 frames a second
        for _ in range(20):
            lab.attacker_bus.send(junk)
        stack.step()
    assert stack.model.speed_kmh > 60.0 and not stack.model.hazards_on
    assert_no_harm(lab)
    assert stack.ecu.dms_lost
    assert not stack.ecu.distrusted and stack.ecu.failure_count == 0

    stack.run_until(S.STOPPED, limit_s=40.0)
    assert stack.model.speed_kmh == 0.0
