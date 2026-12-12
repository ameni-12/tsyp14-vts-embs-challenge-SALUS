import pytest
from dms_rig import Rig


@pytest.fixture
def make_rig():
    """Build rigs that are shut down when the test ends."""
    rigs: list[Rig] = []

    def make(*args, **kwargs) -> Rig:
        rigs.append(Rig(*args, **kwargs))
        return rigs[-1]

    yield make
    for rig in rigs:
        rig.close()
