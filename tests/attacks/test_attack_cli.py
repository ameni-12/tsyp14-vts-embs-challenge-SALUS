import json

import pytest

from cabinguard.attacks import ATTACKS
from cabinguard.attacks.__main__ import main


def test_every_attack_is_registered():
    assert set(ATTACKS) == {"replay", "spoof", "tamper", "skip_warning", "permit_guess", "flood",
                            "downgrade", "fuzz", "silence", "sniff_privacy"}


def test_cli_prints_one_json_line_per_run(capsys):
    code = main(["fuzz", "--count", "30", "--settle-s", "0"])
    out = capsys.readouterr().out.strip().splitlines()
    assert len(out) == 1
    record = json.loads(out[0])
    assert set(record) == {"name", "frames_sent", "observed", "held", "evidence"}
    assert record["name"] == "fuzz" and record["frames_sent"] == 30
    assert code == (0 if record["held"] else 1)


def test_cli_refuses_a_flood_that_could_hurt_the_host(capsys):
    assert main(["flood", "--rate-fps", "100000000", "--settle-s", "0"]) == 2
    assert "error" in json.loads(capsys.readouterr().out)


def test_compromised_mode_never_creates_a_key(capsys):
    with pytest.raises(SystemExit) as err:
        main(["skip_warning", "--compromised"])
    assert "never creates keys" in str(err.value)
