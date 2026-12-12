"""Attack tools for the CabinGuard demo. Run: python -m cabinguard.attacks <name>.

Every attack is a function `attack(bus, options) -> AttackResult`. Buses come only from
`cabinguard.protocol.bus.open_bus` (virtual, local UDP multicast, vcan).
"""

from collections.abc import Callable

from cabinguard.attacks.core import AttackOptions, AttackResult
from cabinguard.attacks.downgrade import downgrade
from cabinguard.attacks.flood import flood
from cabinguard.attacks.fuzz import fuzz
from cabinguard.attacks.permit_guess import permit_guess
from cabinguard.attacks.privacy import sniff_privacy
from cabinguard.attacks.replay import replay
from cabinguard.attacks.silence import silence
from cabinguard.attacks.skip_warning import skip_warning
from cabinguard.attacks.spoof import spoof
from cabinguard.attacks.tamper import tamper

ATTACKS: dict[str, Callable] = {
    "replay": replay, "spoof": spoof, "tamper": tamper, "skip_warning": skip_warning,
    "permit_guess": permit_guess, "flood": flood, "downgrade": downgrade, "fuzz": fuzz,
    "silence": silence, "sniff_privacy": sniff_privacy,
}

__all__ = ["ATTACKS", "AttackOptions", "AttackResult"]
