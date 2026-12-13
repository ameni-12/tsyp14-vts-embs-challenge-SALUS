"""What the assistant may do, decided here and not by the language model.

- `Gate` follows the DMS states (it is an HmiSink) and is open only in normal driving.
- `Limiter` keeps the assistant from being used to flood the laptop or the paid services.
- `shape_reply` turns whatever the model returned into something safe to speak: a fixed
  recorded line for the topics that must never be generated, otherwise a short sentence with
  an allowed emotion and only allowed voice tags.
"""

from __future__ import annotations

import re
import unicodedata
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

from salus.protocol.ids import SystemState
from salus.protocol.interfaces import HmiEvent
from salus.sensors.readings import Readings

OPEN_STATES = frozenset({SystemState.MONITORING, SystemState.DEGRADED})

MAX_SAY_CHARS = 220  # about 25 words: a driver should not listen for long
MAX_HEARD_CHARS = 400
HISTORY_TURNS = 6
HISTORY_IDLE_S = 600.0  # forget the conversation after 10 minutes of silence

LANGUAGES = ("tn", "fr", "en")
TOPICS = ("chat", "salus_info", "tired", "unwell", "call_help", "stop_car", "im_ok", "off_topic")
# Calm delivery only: no "angry", "fearful", "disgusted" or "whisper" in a moving car.
EMOTIONS = ("", "happy", "surprised", "sad")
MAX_EMOTION_INTENSITY = 1.0
VOICE_TAGS = frozenset({"pause-short", "pause", "breath", "hmm", "euh", "laugh"})

# Topics answered by a fixed recorded line (mobile/src/voice/script.json), never by generated text.
FIXED_LINES = {
    "unwell": "L50",     # "Stop when it is safe. Call 190." (medical, reviewed)
    "call_help": "L50",  # the automatic call is not built: same instruction
    "stop_car": "L54",   # "I cannot stop the car. Stop when it is safe."
    "im_ok": "L55",      # "There is no alert right now."
}
NOT_UNDERSTOOD = "L57"

# Said by the driver: go to L50 even if the model is unreachable or answers otherwise.
UNWELL_WORDS = (
    # English
    "unwell", "sick", "chest pain", "heart attack", "can't breathe", "cannot breathe",
    "dizzy", "faint", "help me",
    # French
    "malade", "mal au coeur", "mal au cœur", "douleur", "poitrine", "je respire pas",
    "étourdi", "vertige", "au secours",
    # Tunisian, Arabizi and Arabic script
    "mridh", "mrid", "9albi", "ma najamch nitnaffes", "dayekh", "dayakh", "3aweni", "3awnouni",
    "مريض", "قلبي", "صدري", "ما نجمش نتنفس", "دايخ", "عاوني", "عاونوني",
)

# Matched on the laptop before the model is asked, so these never depend on the network.
CALL_WORDS = (
    "call 190", "call 198", "call an ambulance", "ambulance", "call for help", "call help",
    "appelle le 190", "appelle une ambulance", "appelle les secours", "les secours",
    "kallem 190", "3ayetli", "3ayet lel", "el 7imaya", "الحماية المدنية", "عيطلي", "عيط ل",
    "كلم 190", "الاسعاف", "الإسعاف",
)
STOP_WORDS = (
    "stop the car", "stop this car", "stop the vehicle", "brake now", "pull over for me",
    "arrête la voiture", "arrete la voiture", "arrête la bagnole", "freine",
    "wa9ef el karhba", "wa9af el karhba", "wa9ef karhba", "وقف الكرهبة", "وقف الكرهبه",
    "وقّف الكرهبة", "حبس الكرهبة",
)
OK_WORDS = (
    "i'm ok", "i am ok", "i'm okay", "i am okay", "i'm fine", "i am fine",
    "je vais bien", "ça va je vais bien", "ana labes", "أنا لاباس", "انا لاباس",
)

_TAG = re.compile(r"\[([^\[\]]{0,24})\]")
_SPACES = re.compile(r"\s+")


def normalise(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower().replace("’", "'")
    return _SPACES.sub(" ", text).strip()


def local_topic(heard: str) -> str | None:
    """The fixed-line topic the driver's words clearly ask for, or None. Most urgent first."""
    lower = normalise(heard)
    for topic, words in (("unwell", UNWELL_WORDS), ("call_help", CALL_WORDS),
                         ("stop_car", STOP_WORDS), ("im_ok", OK_WORDS)):
        if any(word in lower for word in words):
            return topic
    return None


def says_unwell(heard: str) -> bool:
    return local_topic(heard) == "unwell"


class Gate:
    """HmiSink: open only in normal driving. `epoch` changes every time the gate closes, so a
    turn that started before an alert can tell, after each await, that it must be dropped."""

    def __init__(self, clock: Callable[[], float], readings: Readings | None = None) -> None:
        self._clock = clock
        self._readings = readings
        self.state: SystemState | None = None
        self.lost_sensor: str | None = None
        self.epoch = 0
        self.started = clock()
        self._on_close: list[Callable[[], None]] = []

    @property
    def open(self) -> bool:
        return self.state in OPEN_STATES

    def on_close(self, callback: Callable[[], None]) -> None:
        self._on_close.append(callback)

    async def publish(self, event: HmiEvent) -> None:
        was_open = self.open
        self.state = event.state
        self.lost_sensor = event.lost_sensor if event.state is SystemState.DEGRADED else None
        # first_aid is deliberately not read: the medical class never reaches the assistant.
        if was_open and not self.open:
            self.epoch += 1
            for callback in self._on_close:
                callback()

    def still(self, epoch: int) -> bool:
        """True while the turn that started at `epoch` may go on."""
        return self.open and self.epoch == epoch

    def context(self) -> dict:
        """The situation given to the model: the live sensor readings (team decision, 13 Dec:
        heart rate and rhythm included, as readings), but no event class, no position and no
        identity."""
        return {
            "state": self.state.name if self.state is not None else "UNKNOWN",
            "lost_sensor": self.lost_sensor,
            "minutes_since_start": int((self._clock() - self.started) // 60),
            "readings": self._readings.snapshot() if self._readings is not None else None,
        }


@dataclass
class Limiter:
    """One turn at a time, at least `gap_s` apart, at most `per_window` per `window_s`."""

    clock: Callable[[], float]
    gap_s: float = 2.0
    per_window: int = 20
    window_s: float = 300.0
    busy: bool = False
    _times: deque = field(default_factory=deque)

    def try_start(self) -> str | None:
        """None if the turn may start, else the reason it may not."""
        now = self.clock()
        if self.busy:
            return "busy"
        while self._times and now - self._times[0] > self.window_s:
            self._times.popleft()
        if self._times and now - self._times[-1] < self.gap_s:
            return "too_soon"
        if len(self._times) >= self.per_window:
            return "too_many"
        self._times.append(now)
        self.busy = True
        return None

    def finish(self) -> None:
        self.busy = False


@dataclass
class History:
    """The last few exchanges, in memory only, forgotten on close or after long silence."""

    clock: Callable[[], float]
    turns: deque = field(default_factory=lambda: deque(maxlen=HISTORY_TURNS))
    last: float = 0.0

    def get(self) -> list[tuple[str, str]]:
        if self.turns and self.clock() - self.last > HISTORY_IDLE_S:
            self.turns.clear()
        return list(self.turns)

    def add(self, heard: str, said: str) -> None:
        self.turns.append((heard, said))
        self.last = self.clock()

    def clear(self) -> None:
        self.turns.clear()


@dataclass(frozen=True)
class Reply:
    """What the phone gets: a fixed line, or a sentence to speak."""

    kind: str  # "line" or "say"
    line: str | None = None
    say: str = ""
    language: str = "tn"
    emotion: str = ""
    topic: str = "chat"


def clean_say(text: str) -> str:
    """Keep allowed voice tags, drop any other [tag], squash spaces, cap the length."""
    def keep(match: re.Match) -> str:
        tag = match.group(1).strip().lower()
        return f"[{tag}]" if tag in VOICE_TAGS else " "

    text = _TAG.sub(keep, text.replace("\n", " "))
    text = _SPACES.sub(" ", text).strip()
    if len(text) > MAX_SAY_CHARS:
        cut = text[:MAX_SAY_CHARS]
        end = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "), cut.rfind("، "))
        text = cut[: end + 1] if end > MAX_SAY_CHARS // 2 else cut.rsplit(" ", 1)[0] + "."
    return text


def shape_reply(raw: object, heard: str) -> Reply:
    """Whatever the model returned (even garbage) becomes a safe Reply."""
    topic = local_topic(heard)
    if topic is not None:
        return Reply("line", line=FIXED_LINES[topic], topic=topic)
    if not isinstance(raw, dict):
        return Reply("line", line=NOT_UNDERSTOOD, topic="other")
    topic = raw.get("topic") if raw.get("topic") in TOPICS else "chat"
    if topic in FIXED_LINES:
        return Reply("line", line=FIXED_LINES[topic], topic=topic)
    say = clean_say(raw.get("say") if isinstance(raw.get("say"), str) else "")
    if not _TAG.sub("", say).strip():
        return Reply("line", line=NOT_UNDERSTOOD, topic="other")
    language = raw.get("language") if raw.get("language") in LANGUAGES else "tn"
    emotion = raw.get("emotion") if raw.get("emotion") in EMOTIONS else ""
    return Reply("say", say=say, language=language, emotion=emotion, topic=topic)
