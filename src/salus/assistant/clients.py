"""Small async clients for Tapra (speech in and out) and Gemini (the reply).

Keys come from the caller (read from the environment at start-up) and go only into request
headers: never into a URL, a log line or an error message. Errors carry the HTTP status and
the service's own short message, nothing from the request.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

import httpx

from salus.assistant.prompt import build_request

TAPRA_API = "https://api.tapra.tn"
GEMINI_API = "https://generativelanguage.googleapis.com/v1beta"
# Chosen on 12 Dec 2026 from scripts/assistant_bench.py: 26/26 cases, model step 0.8 s median.
# gemini-4-hydrogen was refused with 429 (free-tier quota) on the same key.
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
STT_MODEL = "tapra-scribe-flash-v1"
TTS_MODEL = "tapra-speak-flash-v1"
TTS_VOICE = "sarra"
STT_LANG = {"tn": "ar", "fr": "fr", "en": "en"}
TTS_LANG = {"tn": "aeb", "fr": "fr", "en": "en"}
# Words Tapra should expect in the driver's speech (its glossary hint).
STT_GLOSSARY = "SALUS, capteur, console, alerte, karhba, labes"
TIMEOUT = httpx.Timeout(15.0, connect=4.0)
RETRY_STATUS = frozenset({429, 500, 502, 503, 504})
RETRY_WAIT_S = (0.5, 1.5, 3.0, 6.0)
USER_AGENT = "salus-assistant/1"


KEYS_FILE_NAME = "assistant.env"  # in the state directory, mode 600, never in the project
_KEY_NAMES = ("TAPRA_API_KEY", "GEMINI_API_KEY")


class ServiceError(Exception):
    """A paid service failed or answered something unusable."""


def _read_keys_file(path: Path) -> dict[str, str]:
    """NAME=value lines (an optional `export`, optional quotes, # comments)."""
    if path.stat().st_mode & 0o077:
        raise SystemExit(f"{path} can be read by other users: run  chmod 600 {path}")
    found: dict[str, str] = {}
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.removeprefix("export ").partition("=")
        found[name.strip()] = value.strip().strip("'\"")
    return found


def _message(response: httpx.Response) -> str:
    try:
        error = response.json().get("error", {})
        text = error.get("message") if isinstance(error, dict) else str(error)
    except (ValueError, AttributeError):
        text = ""
    return f"HTTP {response.status_code}" + (f": {str(text)[:120]}" if text else "")


def _retry_after(response: httpx.Response) -> float | None:
    """Seconds the service asks us to wait (Retry-After header or Google's retryDelay)."""
    header = response.headers.get("retry-after")
    if header and header.replace(".", "", 1).isdigit():
        return float(header)
    match = re.search(r'"retryDelay":\s*"(\d+(?:\.\d+)?)s"', response.text[:4000])
    return float(match.group(1)) if match else None


async def post_with_retry(client: httpx.AsyncClient, url: str, *, attempts: int,
                          max_wait_s: float, label: str, **kwargs) -> httpx.Response:
    """POST, retrying overload (429/5xx) and timeouts a few times. Raises ServiceError."""
    last = "no attempt"
    for attempt in range(attempts):
        wait = RETRY_WAIT_S[min(attempt, len(RETRY_WAIT_S) - 1)]
        try:
            response = await client.post(url, **kwargs)
        except (httpx.TimeoutException, httpx.TransportError) as error:
            last = f"{label} {type(error).__name__}"
        else:
            if response.status_code not in RETRY_STATUS:
                return response
            last = f"{label} {_message(response)}"
            asked = _retry_after(response)
            if asked is not None:
                wait = asked
        if attempt + 1 == attempts or wait > max_wait_s:
            break
        await asyncio.sleep(wait)
    raise ServiceError(last)


def thinking_level(model: str) -> str:
    """As little thinking as the model allows: a driver is waiting for a short sentence.
    Gemini 4 and 3.8 accept "low" at the least; the others accept "minimal"."""
    return "low" if model.startswith(("gemini-4", "gemini-3.8")) else "minimal"


def parse_json_reply(text: str) -> object:
    """The JSON object in the model's text, tolerating a ```json fence around it."""
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`").removeprefix("json").strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object")
    return json.loads(text[start:end + 1])


@dataclass
class Keys:
    tapra: str
    gemini: str
    gemini_model: str = DEFAULT_GEMINI_MODEL

    @classmethod
    def from_env(cls, env: dict | None = None) -> Keys:
        env = os.environ if env is None else env
        missing = [n for n in ("TAPRA_API_KEY", "GEMINI_API_KEY") if not env.get(n)]
        if missing:
            raise SystemExit(f"the assistant needs {' and '.join(missing)} in this shell "
                             "(export it; never write it into a file of the project)")
        return cls(env["TAPRA_API_KEY"], env["GEMINI_API_KEY"],
                   env.get("SALUS_GEMINI_MODEL") or DEFAULT_GEMINI_MODEL)

    @classmethod
    def load(cls, env: dict | None = None, path: Path | None = None) -> Keys | None:
        """The keys from the shell, else from the owner-only KEYS_FILE_NAME in the state
        directory (outside the project). None when either key is missing: the DMS then runs
        without the assistant. A file that others can read is refused, naming no key."""
        env = os.environ if env is None else env
        found = {n: env[n] for n in (*_KEY_NAMES, "SALUS_GEMINI_MODEL") if env.get(n)}
        if not all(n in found for n in _KEY_NAMES):
            if path is None:
                from salus.protocol.keys import state_dir  # avoids an import cycle
                path = state_dir() / KEYS_FILE_NAME
            found = _read_keys_file(path) if path.is_file() else {}
        if not all(found.get(n) for n in _KEY_NAMES):
            return None
        return cls(found["TAPRA_API_KEY"], found["GEMINI_API_KEY"],
                   found.get("SALUS_GEMINI_MODEL") or DEFAULT_GEMINI_MODEL)

    def __repr__(self) -> str:  # never print a key, even in a traceback
        return f"Keys(gemini_model={self.gemini_model!r})"


class Tapra:
    def __init__(self, key: str, client: httpx.AsyncClient, *, attempts: int = 2,
                 max_wait_s: float = 2.0) -> None:
        self._headers = {"Authorization": f"Bearer {key}"}
        self._client = client
        self._retry = {"attempts": attempts, "max_wait_s": max_wait_s}

    async def transcribe(self, audio: bytes, mime: str, lang: str) -> str:
        response = await post_with_retry(
            self._client, f"{TAPRA_API}/v1/audio/transcriptions", label="speech-to-text",
            **self._retry,
            headers=self._headers,
            files={"file": ("speech", audio, mime)},
            data={"model": STT_MODEL, "language": STT_LANG.get(lang, "ar"),
                  "punctuation": "true", "prompt": STT_GLOSSARY},
        )
        if response.status_code != 200:
            raise ServiceError(f"speech-to-text {_message(response)}")
        text = response.json().get("text")
        if not isinstance(text, str):
            raise ServiceError("speech-to-text sent no text")
        return text.strip()

    async def speak(self, text: str, lang: str, emotion: str) -> bytes:
        form = {
            "input": text, "model": TTS_MODEL, "language": TTS_LANG.get(lang, "aeb"),
            "voice": TTS_VOICE, "stability": "steady", "style": "conversation",
            "loudness": "social", "response_format": "mp3",
            "numbers": "derja" if lang == "tn" else "french",
        }
        if emotion:
            form.update(emotion=emotion, emotion_intensity="0.8")
        response = await post_with_retry(
            self._client, f"{TAPRA_API}/v1/audio/speech", label="text-to-speech",
            **self._retry, headers=self._headers, data=form)
        if response.status_code != 200:
            raise ServiceError(f"text-to-speech {_message(response)}")
        if not response.content:
            raise ServiceError("text-to-speech sent no audio")
        return response.content


class Gemini:
    def __init__(self, key: str, model: str, client: httpx.AsyncClient, *, attempts: int = 2,
                 max_wait_s: float = 2.0) -> None:
        self._headers = {"x-goog-api-key": key}
        self._url = f"{GEMINI_API}/models/{model}:generateContent"
        self._thinking = thinking_level(model)
        self._client = client
        self._retry = {"attempts": attempts, "max_wait_s": max_wait_s}

    async def reply(self, history: list[tuple[str, str]], situation: dict, heard: str) -> object:
        """The model's JSON answer, parsed (not yet checked: policy.shape_reply does that).
        A blocked or empty answer raises ServiceError: the phone then says "unavailable"
        rather than "I did not understand", which would blame the driver."""
        body = build_request(history, situation, heard, thinking_level=self._thinking)
        response = await post_with_retry(self._client, self._url, label="Gemini",
                                         **self._retry, headers=self._headers, json=body)
        if response.status_code != 200:
            raise ServiceError(f"Gemini {_message(response)}")
        data = response.json()
        try:
            candidate = data["candidates"][0]
            text = "".join(p.get("text", "") for p in candidate["content"]["parts"]
                           if not p.get("thought"))
            return parse_json_reply(text)
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            why = (data.get("promptFeedback", {}).get("blockReason")
                   or (data.get("candidates") or [{}])[0].get("finishReason") or "no text")
            raise ServiceError(f"Gemini gave no usable answer ({why})") from None


def http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=TIMEOUT, headers={"User-Agent": USER_AGENT})
