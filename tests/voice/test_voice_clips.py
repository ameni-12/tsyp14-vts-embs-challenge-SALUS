"""scripts/voice_clips.py against a fake Tapra: no network, no key, no money."""

import base64
import importlib.util
import io
import json
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("voice_clips", ROOT / "scripts" / "voice_clips.py")
vc = importlib.util.module_from_spec(_spec)
sys.modules["voice_clips"] = vc  # dataclasses look the module up by name
_spec.loader.exec_module(vc)

KEY = "tapra_sk_live_" + "x" * 32
MP3 = b"ID3fake-mp3-bytes"


def script_file(tmp_path: Path, lines: list[dict]) -> Path:
    path = tmp_path / "script.json"
    path.write_text(json.dumps({"lines": lines}), encoding="utf-8")
    return path


def line(id_, tn="Labes?", en="Are you OK?", *, medical=False, reviewed=None, max_s=None):
    return {"id": id_, "tn": tn, "en": en, "medical": medical, "reviewedBy": reviewed,
            "maxSeconds": max_s}


class FakeTapra:
    def __init__(self, duration=0.8, status=200):
        self.requests: list[httpx.Request] = []
        self.duration = duration
        self.status = status

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status, json={"error": {"type": "x", "message": "no money"}})
        return httpx.Response(200, headers={"X-Tapra-Cost-Tnd": "0.010"}, json={
            "audio": base64.b64encode(MP3).decode(), "duration": self.duration,
            "text": "لاباس؟", "converted": True})

    def form(self, i: int) -> dict[str, str]:
        body = self.requests[i].content.decode()
        return dict(pair.split("=", 1) for pair in body.split("&"))


@pytest.fixture
def env(tmp_path):
    assets = tmp_path / "assets"
    return {"assets": assets, "manifest_path": assets / "manifest.json",
            "clip_map": tmp_path / "clips.generated.ts"}


def run(env, script, fake, **kw):
    client = httpx.Client(transport=httpx.MockTransport(fake))
    kw.setdefault("key", KEY)
    return vc.generate("tn", script=script, client=client, out=io.StringIO(), **env, **kw)


def test_generate_writes_clip_manifest_and_map(tmp_path, env):
    fake = FakeTapra()
    result = run(env, script_file(tmp_path, [line("L01")]), fake)
    assert result["made"] == ["L01"]
    clip = env["assets"] / "tn" / "L01.mp3"
    assert clip.read_bytes() == MP3
    entry = json.loads(env["manifest_path"].read_text())["clips"]["tn/L01"]
    assert entry["sha256"] == vc.sha256_file(clip)
    assert entry["arabic"] == "لاباس؟"
    assert entry["source"] == "tapra:tapra-speak-v1:sarra"
    clip_map = env["clip_map"].read_text()
    assert "require('../../assets/voice/tn/L01.mp3')" in clip_map
    assert 'L01: "لاباس؟"' in clip_map
    form = fake.form(0)
    assert form["language"] == "aeb" and form["response_format"] == "json"


def test_key_goes_only_in_the_header(tmp_path, env):
    fake = FakeTapra()
    run(env, script_file(tmp_path, [line("L01")]), fake)
    request = fake.requests[0]
    assert request.headers["Authorization"] == f"Bearer {KEY}"
    assert KEY not in request.content.decode()
    assert KEY not in str(request.url)
    for path in [env["manifest_path"], env["clip_map"]]:
        assert KEY not in path.read_text()
    assert request.headers["Idempotency-Key"]


def test_unchanged_clip_is_not_paid_for_twice(tmp_path, env):
    script = script_file(tmp_path, [line("L01")])
    fake = FakeTapra()
    run(env, script, fake)
    second = run(env, script, fake)
    assert len(fake.requests) == 1
    assert second["made"] == [] and "L01: unchanged" in second["skipped"]


def test_changed_text_is_made_again(tmp_path, env):
    fake = FakeTapra()
    run(env, script_file(tmp_path, [line("L01", tn="Labes?")]), fake)
    run(env, script_file(tmp_path, [line("L01", tn="Labes 3lik?")]), fake)
    assert len(fake.requests) == 2


def test_recording_is_never_replaced(tmp_path, env):
    script = script_file(tmp_path, [line("L01", tn="new text")])
    clip = env["assets"] / "tn" / "L01.mp3"
    clip.parent.mkdir(parents=True)
    clip.write_bytes(b"my own voice")
    vc.adopt("L01", "tn", script=script, **env)
    fake = FakeTapra()
    result = run(env, script, fake)
    assert fake.requests == []
    assert clip.read_bytes() == b"my own voice"
    assert "L01: human recording kept" in result["skipped"]


def test_medical_line_needs_text_and_a_reviewer(tmp_path, env):
    lines = [line("L20", tn=None, medical=True),
             line("L21", tn="nass", medical=True),
             line("L22", tn="nass", medical=True, reviewed="doctor, 2026-12-14")]
    fake = FakeTapra()
    result = run(env, script_file(tmp_path, lines), fake)
    assert result["made"] == ["L22"]
    assert "L20: no reviewed text yet in tn" in result["skipped"]
    assert "L21: medical line not reviewed" in result["skipped"]


def test_nothing_is_sent_above_the_cost_limit(tmp_path, env):
    fake = FakeTapra()
    long_text = "x" * 4000  # 4000 chars at 0.34 TND per 1000 = 1.36 TND
    with pytest.raises(vc.BuildError, match="above --max-cost"):
        run(env, script_file(tmp_path, [line("L01", tn=long_text)]), fake, max_cost=1.0)
    assert fake.requests == []


def test_missing_key_stops_before_any_request(tmp_path, env, monkeypatch):
    monkeypatch.delenv("TAPRA_API_KEY", raising=False)
    fake = FakeTapra()
    with pytest.raises(vc.BuildError, match="TAPRA_API_KEY"):
        run(env, script_file(tmp_path, [line("L01")]), fake, key="")
    assert fake.requests == []


def test_too_long_clip_is_flagged(tmp_path, env):
    fake = FakeTapra(duration=1.4)
    result = run(env, script_file(tmp_path, [line("L10_7", max_s=1.0)]), fake)
    assert result["too_long"] == ["L10_7: 1.40 s > 1.00 s"]
    assert json.loads(env["manifest_path"].read_text())["clips"]["tn/L10_7"]["tooLong"]


def test_tapra_error_is_reported_and_earlier_clips_are_kept(tmp_path, env):
    script = script_file(tmp_path, [line("L01"), line("L02", tn="Behi")])
    calls = {"n": 0}
    ok = FakeTapra()
    broke = FakeTapra(status=402)

    def flaky(request):
        calls["n"] += 1
        return ok(request) if calls["n"] == 1 else broke(request)

    with pytest.raises(vc.BuildError, match="402: no money"):
        run(env, script, flaky)
    clips = json.loads(env["manifest_path"].read_text())["clips"]
    assert list(clips) == ["tn/L01"]
    assert "L01" in env["clip_map"].read_text() and "L02" not in env["clip_map"].read_text()


def test_check_finds_missing_and_changed_files(tmp_path, env):
    run(env, script_file(tmp_path, [line("L01"), line("L02", tn="Behi")]), FakeTapra())
    (env["assets"] / "tn" / "L01.mp3").write_bytes(b"edited")
    (env["assets"] / "tn" / "L02.mp3").unlink()
    problems = vc.check(json.loads(env["manifest_path"].read_text()), env["assets"])
    assert any("tn/L01: file changed" in p for p in problems)
    assert any("tn/L02: file missing" in p for p in problems)


def test_estimate_uses_tapra_prices_and_minimum():
    jobs = [vc.Job("a", "tn", "x" * 1000, None), vc.Job("b", "tn", "x", None)]
    assert vc.estimate_tnd(jobs, "tapra-speak-v1") == pytest.approx(0.343)
    assert vc.estimate_tnd(jobs, "tapra-speak-flash-v1") == pytest.approx(0.153)


def test_real_script_is_valid():
    lines = vc.load_script()
    ids = [x["id"] for x in lines]
    assert len(ids) == len(set(ids))
    for x in lines:
        assert x["en"], x["id"]
        if x["medical"]:  # Tunisian drafts exist; none is signed by the medical reviewer yet
            assert x["reviewedBy"] is None, x["id"]
        else:
            assert x["tn"], x["id"]
    for d in range(2, 10):
        assert f"L10_{d}" in ids and f"L11_{d}" in ids
