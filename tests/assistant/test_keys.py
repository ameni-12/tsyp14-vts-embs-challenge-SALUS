"""Where the assistant finds its keys: the shell first, then an owner-only file outside the
project. No keys means no assistant, never a crash."""

import os

import pytest

from salus.assistant.clients import KEYS_FILE_NAME, Keys


def _write(path, text, mode=0o600):
    path.write_text(text)
    os.chmod(path, mode)
    return path


def test_keys_come_from_the_shell_first(tmp_path):
    _write(tmp_path / KEYS_FILE_NAME, "TAPRA_API_KEY=file-t\nGEMINI_API_KEY=file-g\n")
    keys = Keys.load({"TAPRA_API_KEY": "env-t", "GEMINI_API_KEY": "env-g"}, tmp_path / KEYS_FILE_NAME)
    assert (keys.tapra, keys.gemini) == ("env-t", "env-g")


def test_keys_come_from_the_owner_only_file(tmp_path):
    path = _write(tmp_path / KEYS_FILE_NAME,
                  "# SALUS assistant\nexport TAPRA_API_KEY=\"file-t\"\nGEMINI_API_KEY='file-g'\n"
                  "SALUS_GEMINI_MODEL=gemini-x\n")
    keys = Keys.load({}, path)
    assert (keys.tapra, keys.gemini, keys.gemini_model) == ("file-t", "file-g", "gemini-x")


def test_no_keys_anywhere_means_no_assistant(tmp_path):
    assert Keys.load({}, tmp_path / KEYS_FILE_NAME) is None


def test_half_the_keys_means_no_assistant(tmp_path):
    path = _write(tmp_path / KEYS_FILE_NAME, "TAPRA_API_KEY=file-t\n")
    assert Keys.load({}, path) is None


def test_a_file_others_can_read_is_refused(tmp_path):
    path = _write(tmp_path / KEYS_FILE_NAME, "TAPRA_API_KEY=t\nGEMINI_API_KEY=g\n", mode=0o644)
    with pytest.raises(SystemExit, match="chmod 600"):
        Keys.load({}, path)


def test_the_refusal_never_shows_a_key(tmp_path):
    path = _write(tmp_path / KEYS_FILE_NAME, "TAPRA_API_KEY=sekrit-t\nGEMINI_API_KEY=sekrit-g\n",
                  mode=0o640)
    with pytest.raises(SystemExit) as raised:
        Keys.load({}, path)
    assert "sekrit" not in str(raised.value)
