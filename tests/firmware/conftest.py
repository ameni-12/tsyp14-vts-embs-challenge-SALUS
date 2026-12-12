"""The firmware built for the host, once per test run: the C tests, the vector replay and the
two board simulators. Skipped where there is no C compiler."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "boards"))  # the test cable lives there

HOST = Path(__file__).parents[2] / "firmware" / "host"


@pytest.fixture(scope="session")
def firmware(tmp_path_factory) -> Path:
    """Directory holding test_core, test_vectors, ecu_sim and sensor_sim."""
    if shutil.which("cc") is None or shutil.which("make") is None:
        pytest.skip("no C compiler: the firmware host build is not tested here")
    build = tmp_path_factory.mktemp("firmware")
    done = subprocess.run(
        ["make", "-C", str(HOST), f"BUILD={build}", f"PYTHON={sys.executable}", "all"],
        capture_output=True, text=True, timeout=600, check=False,
        env={**os.environ, "ASAN_OPTIONS": "detect_leaks=0"})
    assert done.returncode == 0, done.stdout + done.stderr
    return build
