import secrets

import pytest
from attack_reference import Rig

from cabinguard.attacks.core import AttackOptions


@pytest.fixture
def rig():
    r = Rig(secrets.token_bytes(16), secrets.token_bytes(32))
    yield r
    r.close()


@pytest.fixture
def opts(rig):
    """Options wired to the rig: fake clock, oracle, scenario hook, measurement tap."""
    def scenario(complete=True):
        rig.dms.run_event(complete=complete)

    return AttackOptions(seed=5, sleep=rig.sleep, now=rig.clock, oracle=rig.ecu.oracle,
                         far_bus=rig.tap, scenario=scenario, settle_s=0.2, record_s=0.3)
