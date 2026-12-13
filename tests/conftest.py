import pytest


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path, monkeypatch):
    """Every test gets its own key directory and the in-process bus unless it asks otherwise."""
    monkeypatch.setenv("SALUS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("SALUS_BUS", "virtual")
    for name in ("TAPRA_API_KEY", "GEMINI_API_KEY"):  # the developer's own keys never leak in
        monkeypatch.delenv(name, raising=False)
