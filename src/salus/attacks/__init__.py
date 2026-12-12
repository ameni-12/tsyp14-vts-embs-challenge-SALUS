"""Attack tools for the SALUS demo. Run: python -m salus.attacks <name>.

Every attack is a function `attack(bus, options) -> AttackResult`. Buses come only from
`salus.protocol.bus.open_bus` (virtual, local UDP multicast, vcan).
"""

from collections.abc import Callable

from salus.attacks.core import AttackOptions, AttackResult
from salus.attacks.downgrade import downgrade
from salus.attacks.flood import flood
from salus.attacks.fuzz import fuzz
from salus.attacks.permit_guess import permit_guess
from salus.attacks.privacy import sniff_privacy
from salus.attacks.replay import replay
from salus.attacks.silence import silence
from salus.attacks.skip_warning import skip_warning
from salus.attacks.spoof import spoof
from salus.attacks.tamper import tamper

ATTACKS: dict[str, Callable] = {
    "replay": replay, "spoof": spoof, "tamper": tamper, "skip_warning": skip_warning,
    "permit_guess": permit_guess, "flood": flood, "downgrade": downgrade, "fuzz": fuzz,
    "silence": silence, "sniff_privacy": sniff_privacy,
}

__all__ = ["ATTACKS", "AttackOptions", "AttackResult"]
