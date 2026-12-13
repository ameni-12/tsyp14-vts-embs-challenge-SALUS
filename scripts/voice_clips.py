"""Build the SALUS voice clips once, on a computer, with Tapra text to speech.

    .venv/bin/python scripts/voice_clips.py plan                     # what would be made, cost
    TAPRA_API_KEY=... .venv/bin/python scripts/voice_clips.py generate --lang tn
    .venv/bin/python scripts/voice_clips.py adopt L10_7 --lang tn    # a human recording replaces it
    .venv/bin/python scripts/voice_clips.py index                    # check files, rewrite the map

Why at build time: the phone must work with no network and send no audio anywhere, and a
speech-service key must never ship inside an app. So the text of each line goes to Tapra once,
from here, and the phone only ever plays the bundled files.

What it reads: mobile/src/voice/script.json (the text of every line).
What it writes: mobile/assets/voice/<lang>/<id>.mp3, mobile/assets/voice/manifest.json
(hash, length, where each clip came from) and mobile/src/voice/clips.generated.ts (the
static require() map the app bundles).

Rules it keeps:
- the key is read from TAPRA_API_KEY only; it is never printed, logged or written to a file;
- a clip marked "recorded" (a human recording) is never replaced;
- a medical line is voiced only when it has text in that language AND a reviewer (reviewedBy);
- a clip whose text and settings have not changed is not paid for again;
- nothing is sent if the estimate is above --max-cost; every request has an Idempotency-Key,
  so a retry after a network error is never charged twice.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
MOBILE = ROOT / "mobile"
SCRIPT = MOBILE / "src" / "voice" / "script.json"
ASSETS = MOBILE / "assets" / "voice"
MANIFEST = ASSETS / "manifest.json"
CLIP_MAP = MOBILE / "src" / "voice" / "clips.generated.ts"

API = "https://api.tapra.tn"
LANGS = {"tn": "aeb", "en": "en"}  # our language name -> Tapra language code
PRICE_TND_PER_1K = {"tapra-speak-v1": 0.340, "tapra-speak-flash-v1": 0.150}
MIN_CHARGE_TND = 0.003  # Tapra Speak's minimum per request
DEFAULT_VOICE = "sarra"  # "Woman. Clear." from GET /v1/voices
DEFAULT_MODEL = "tapra-speak-v1"
SEED = 7  # same seed and text give the same take, so a rebuild sounds the same
DURATION_SLACK_S = 0.05
TIMEOUT_S = 60.0


class BuildError(Exception):
    """A problem the user must fix; printed without a traceback."""


@dataclass(frozen=True)
class Job:
    id: str
    lang: str
    text: str
    max_seconds: float | None

    def form(self, model: str, voice: str) -> dict[str, str]:
        """Everything sent to Tapra for this clip. The key is not part of it."""
        return {
            "input": self.text,
            "model": model,
            "language": LANGS[self.lang],
            "voice": voice,
            "seed": str(SEED),
            "stability": "steady",
            "loudness": "social",
            "numbers": "derja" if self.lang == "tn" else "french",
            "response_format": "json",
            "audio_format": "mp3",
        }

    def fingerprint(self, model: str, voice: str) -> str:
        blob = json.dumps(self.form(model, voice), sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(blob.encode()).hexdigest()


def load_script(path: Path = SCRIPT) -> list[dict]:
    lines = json.loads(path.read_text(encoding="utf-8"))["lines"]
    seen: set[str] = set()
    for line in lines:
        if line["id"] in seen:
            raise BuildError(f"duplicate line id {line['id']}")
        seen.add(line["id"])
    return lines


def load_manifest(path: Path = MANIFEST) -> dict:
    if not path.exists():
        return {"clips": {}}
    return json.loads(path.read_text(encoding="utf-8"))


def save_manifest(manifest: dict, path: Path = MANIFEST) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    clips = dict(sorted(manifest["clips"].items()))
    path.write_text(json.dumps({"clips": clips}, ensure_ascii=False, indent=1) + "\n",
                    encoding="utf-8")


def key_of(line_id: str, lang: str) -> str:
    return f"{lang}/{line_id}"


def clip_path(line_id: str, lang: str, assets: Path = ASSETS) -> Path:
    return assets / lang / f"{line_id}.mp3"


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def select(lines: Iterable[dict], lang: str, manifest: dict, model: str, voice: str,
           only: set[str] | None, assets: Path) -> tuple[list[Job], list[str]]:
    """Clips to make now, and a reason for every line that is skipped."""
    jobs: list[Job] = []
    skipped: list[str] = []
    for line in lines:
        if only is not None and line["id"] not in only:
            continue
        text = line.get(lang)
        if not text:
            why = "no reviewed text yet" if line.get("medical") else "no text"
            skipped.append(f"{line['id']}: {why} in {lang}")
            continue
        if line.get("medical") and not line.get("reviewedBy"):
            skipped.append(f"{line['id']}: medical line not reviewed")
            continue
        job = Job(line["id"], lang, text, line.get("maxSeconds"))
        entry = manifest["clips"].get(key_of(job.id, lang))
        path = clip_path(job.id, lang, assets)
        if entry and entry.get("source") == "recorded":
            skipped.append(f"{job.id}: human recording kept")
            continue
        if (entry and entry.get("fingerprint") == job.fingerprint(model, voice)
                and path.exists() and sha256_file(path) == entry.get("sha256")):
            skipped.append(f"{job.id}: unchanged")
            continue
        jobs.append(job)
    return jobs, skipped


def estimate_tnd(jobs: Iterable[Job], model: str) -> float:
    price = PRICE_TND_PER_1K[model]
    return round(sum(max(MIN_CHARGE_TND, len(j.text) / 1000 * price) for j in jobs), 3)


def synthesize(client: httpx.Client, job: Job, model: str, voice: str, key: str) -> tuple[dict, float]:
    """One clip from Tapra. Returns the JSON body and the cost Tapra reported."""
    response = client.post(
        f"{API}/v1/audio/speech",
        data=job.form(model, voice),
        headers={
            "Authorization": f"Bearer {key}",
            "Idempotency-Key": job.fingerprint(model, voice)[:64],
        },
    )
    if response.status_code != 200:
        try:
            message = response.json()["error"]["message"]
        except (ValueError, KeyError, TypeError):
            message = response.text[:200]
        raise BuildError(f"{job.id}: Tapra answered {response.status_code}: {message}")
    body = response.json()
    if not isinstance(body.get("audio"), str):
        raise BuildError(f"{job.id}: Tapra sent no audio")
    return body, float(response.headers.get("X-Tapra-Cost-Tnd", "0") or 0)


def generate(lang: str, *, model: str = DEFAULT_MODEL, voice: str = DEFAULT_VOICE,
             only: set[str] | None = None, max_cost: float = 2.0, key: str | None = None,
             client: httpx.Client | None = None, script: Path = SCRIPT,
             assets: Path = ASSETS, manifest_path: Path = MANIFEST,
             clip_map: Path = CLIP_MAP, out=sys.stdout) -> dict:
    if lang not in LANGS:
        raise BuildError(f"unknown language {lang!r}; use one of {', '.join(LANGS)}")
    if model not in PRICE_TND_PER_1K:
        raise BuildError(f"unknown model {model!r}")
    manifest = load_manifest(manifest_path)
    jobs, skipped = select(load_script(script), lang, manifest, model, voice, only, assets)
    cost = estimate_tnd(jobs, model)
    print(f"{len(jobs)} clips to make in {lang}, about {cost:.3f} TND with {model}", file=out)
    if not jobs:
        write_clip_map(manifest, clip_map, assets)
        return {"made": [], "too_long": [], "skipped": skipped, "spent_tnd": 0.0}
    if cost > max_cost:
        raise BuildError(f"estimate {cost:.3f} TND is above --max-cost {max_cost:.3f}; "
                         "raise it or use --only")
    key = key if key is not None else os.environ.get("TAPRA_API_KEY", "")
    if not key:
        raise BuildError("TAPRA_API_KEY is not set (export it in this shell; never write it "
                         "into a file of the project)")
    own_client = client is None
    client = client or httpx.Client(timeout=TIMEOUT_S, headers={"User-Agent": "voice-clip-builder/1"})
    made: list[str] = []
    too_long: list[str] = []
    spent = 0.0
    try:
        for job in jobs:
            body, charged = synthesize(client, job, model, voice, key)
            spent += charged
            path = clip_path(job.id, lang, assets)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(base64.b64decode(body["audio"], validate=True))
            duration = float(body.get("duration") or 0.0)
            entry = {
                "source": f"tapra:{model}:{voice}",
                "fingerprint": job.fingerprint(model, voice),
                "sha256": sha256_file(path),
                "durationS": round(duration, 3),
                "text": job.text,
                "arabic": body.get("text") if lang == "tn" and body.get("converted") else None,
            }
            if job.max_seconds is not None and duration > job.max_seconds + DURATION_SLACK_S:
                entry["tooLong"] = True
                too_long.append(f"{job.id}: {duration:.2f} s > {job.max_seconds:.2f} s")
            manifest["clips"][key_of(job.id, lang)] = entry
            save_manifest(manifest, manifest_path)  # after every clip: a crash loses nothing paid
            made.append(job.id)
            print(f"  {job.id}  {duration:.2f} s", file=out)
    finally:
        if own_client:
            client.close()
        write_clip_map(manifest, clip_map, assets)
    return {"made": made, "too_long": too_long, "skipped": skipped, "spent_tnd": round(spent, 3)}


def adopt(line_id: str, lang: str, *, assets: Path = ASSETS, manifest_path: Path = MANIFEST,
          clip_map: Path = CLIP_MAP, script: Path = SCRIPT) -> dict:
    """Mark the file now at <lang>/<id>.mp3 as a human recording, so it is never replaced."""
    if line_id not in {line["id"] for line in load_script(script)}:
        raise BuildError(f"no line {line_id} in the script")
    path = clip_path(line_id, lang, assets)
    if not path.exists():
        raise BuildError(f"put the recording at {path} first (mp3)")
    manifest = load_manifest(manifest_path)
    entry = {"source": "recorded", "sha256": sha256_file(path), "durationS": None,
             "text": next(line.get(lang) for line in load_script(script) if line["id"] == line_id),
             "arabic": None}
    manifest["clips"][key_of(line_id, lang)] = entry
    save_manifest(manifest, manifest_path)
    write_clip_map(manifest, clip_map, assets)
    return entry


def check(manifest: dict, assets: Path = ASSETS) -> list[str]:
    """Every clip in the manifest exists and has the recorded hash."""
    problems = []
    for key, entry in manifest["clips"].items():
        lang, line_id = key.split("/", 1)
        path = clip_path(line_id, lang, assets)
        if not path.exists():
            problems.append(f"{key}: file missing")
        elif sha256_file(path) != entry["sha256"]:
            problems.append(f"{key}: file changed since it was made (run adopt if it is a recording)")
    return problems


def write_clip_map(manifest: dict, clip_map: Path = CLIP_MAP, assets: Path = ASSETS) -> None:
    """The app can bundle only files named in a static require(); this writes that list."""
    by_line: dict[str, dict[str, str]] = {}
    for key in sorted(manifest["clips"]):
        lang, line_id = key.split("/", 1)
        if clip_path(line_id, lang, assets).exists():
            by_line.setdefault(line_id, {})[lang] = f"../../assets/voice/{lang}/{line_id}.mp3"
    out = ["// Written by scripts/voice_clips.py. Do not edit: run `voice_clips.py index`.",
           "// Bundled clips by line and language; a missing entry means no audio yet.",
           "",
           "export const CLIPS: Readonly<Record<string, Readonly<Record<string, number>>>> = {"]
    for line_id, langs in by_line.items():
        parts = ", ".join(f"{lang}: require('{rel}')" for lang, rel in sorted(langs.items()))
        out.append(f"  {line_id}: {{ {parts} }},")
    out.append("};")
    out.append("")
    out.append("// Tunisian lines in Arabic script, as Tapra converted them (for the script setting).")
    out.append("export const ARABIC: Readonly<Record<string, string>> = {")
    for key in sorted(manifest["clips"]):
        lang, line_id = key.split("/", 1)
        arabic = manifest["clips"][key].get("arabic")
        if lang == "tn" and arabic:
            out.append(f"  {line_id}: {json.dumps(arabic, ensure_ascii=False)},")
    out.append("};")
    clip_map.parent.mkdir(parents=True, exist_ok=True)
    clip_map.write_text("\n".join(out) + "\n", encoding="utf-8")


def plan(out=sys.stdout, script: Path = SCRIPT, assets: Path = ASSETS,
         manifest_path: Path = MANIFEST) -> None:
    manifest = load_manifest(manifest_path)
    lines = load_script(script)
    for lang in LANGS:
        jobs, skipped = select(lines, lang, manifest, DEFAULT_MODEL, DEFAULT_VOICE, None, assets)
        chars = sum(len(j.text) for j in jobs)
        costs = ", ".join(f"{estimate_tnd(jobs, m):.3f} TND with {m}" for m in PRICE_TND_PER_1K)
        print(f"{lang}: {len(jobs)} clips to make, {chars} characters: {costs}", file=out)
        for reason in skipped:
            print(f"    skip {reason}", file=out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("plan", help="list what would be made and the cost; sends nothing")
    gen = sub.add_parser("generate", help="make the missing or changed clips with Tapra")
    gen.add_argument("--lang", default="tn", choices=sorted(LANGS))
    gen.add_argument("--model", default=DEFAULT_MODEL, choices=sorted(PRICE_TND_PER_1K))
    gen.add_argument("--voice", default=DEFAULT_VOICE)
    gen.add_argument("--only", help="comma-separated line ids, e.g. L10T,L11T,L14")
    gen.add_argument("--max-cost", type=float, default=2.0, help="TND; nothing is sent above it")
    ado = sub.add_parser("adopt", help="mark a clip file as a human recording")
    ado.add_argument("line_id")
    ado.add_argument("--lang", default="tn", choices=sorted(LANGS))
    sub.add_parser("index", help="check every clip's hash and rewrite the app's clip map")
    args = parser.parse_args(argv)
    try:
        if args.command == "generate":
            only = set(args.only.split(",")) if args.only else None
            result = generate(args.lang, model=args.model, voice=args.voice, only=only,
                              max_cost=args.max_cost)
            print(f"made {len(result['made'])}, charged {result['spent_tnd']:.3f} TND")
            for item in result["too_long"]:
                print(f"  TOO LONG for its window: {item} (shorten the text)")
            return 1 if result["too_long"] else 0
        if args.command == "adopt":
            adopt(args.line_id, args.lang)
            print(f"{args.lang}/{args.line_id} is now a recording and will never be replaced")
            return 0
        if args.command == "index":
            manifest = load_manifest()
            problems = check(manifest)
            write_clip_map(manifest)
            for problem in problems:
                print(f"  {problem}")
            print(f"{len(manifest['clips'])} clips, {len(problems)} problems")
            return 1 if problems else 0
        plan()
        return 0
    except BuildError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
