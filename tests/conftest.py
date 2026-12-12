import pytest


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path, monkeypatch):
    """Every test gets its own key directory and the in-process bus unless it asks otherwise."""
    monkeypatch.setenv("CABINGUARD_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("CABINGUARD_BUS", "virtual")
