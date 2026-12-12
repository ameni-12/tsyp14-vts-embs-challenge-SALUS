"""The portable C core against the Python implementation, and its own C unit tests.

Both run under AddressSanitizer and UndefinedBehaviorSanitizer with warnings as errors.
"""

import shutil
import subprocess

import firmware_vectors
import pytest

from conftest import HOST


def run(program, *args) -> subprocess.CompletedProcess:
    return subprocess.run([str(program), *map(str, args)], capture_output=True, text=True,
                          timeout=600, check=False)


def test_c_core_gives_the_python_answer_on_every_vector(firmware, tmp_path):
    vectors = firmware_vectors.all_vectors()
    kinds = {line.split(" ", 1)[0] for line in vectors}
    assert {"cmac", "crc", "hmac", "permit", "seal", "open", "frame", "veh", "tick"} <= kinds
    verdicts = {line.split()[5] for line in vectors if line.startswith("open ")}
    assert verdicts == {"ok", "length", "crc", "tag", "stale"}  # accept and every reject
    path = tmp_path / "vectors.txt"
    path.write_text("\n".join(vectors) + "\n")
    done = run(firmware / "test_vectors", path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "checks passed" in done.stdout
    assert int(done.stdout.split()[1]) > 100_000

    # The runner really compares: one flipped bit in an expected tag must fail it.
    at = next(i for i, line in enumerate(vectors) if line.startswith("seal "))
    fields = vectors[at].split()
    fields[-1] = fields[-1][:-1] + ("0" if fields[-1][-1] != "0" else "1")
    path.write_text("\n".join([*vectors[:at], " ".join(fields), *vectors[at + 1:]]) + "\n")
    done = run(firmware / "test_vectors", path)
    assert done.returncode != 0 and f"line {at + 1}" in done.stdout + done.stderr


def test_c_unit_tests_pass(firmware):
    done = run(firmware / "test_core")
    assert done.returncode == 0, done.stdout + done.stderr
    assert ", 0 failed" in done.stdout


def test_both_sketches_type_check_against_the_documented_arduino_calls():
    """Not a firmware build (that takes PlatformIO): the host C++ compiler reads the two
    sketches against stand-in Arduino headers, so a typo or a wrong call does not wait for
    the day a board is plugged in."""
    if shutil.which("c++") is None and shutil.which("g++") is None:
        pytest.skip("no C++ compiler")
    done = subprocess.run(["make", "-C", str(HOST), "sketch-check"], capture_output=True,
                          text=True, timeout=120, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
