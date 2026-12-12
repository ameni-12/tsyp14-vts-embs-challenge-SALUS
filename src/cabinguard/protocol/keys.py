"""Key files and the persisted trip counter. Keys never live in the repository.

State directory: $CABINGUARD_STATE_DIR, or ~/.local/state/cabinguard.
"""

import fcntl
import json
import os
import secrets
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

CAN_KEY_NAME = "can.key"  # AES-128, shared by the DMS and the ECU
PSAP_KEY_NAME = "psap.key"  # AES-256, shared by the DMS and the emergency centre only
TRIPS_NAME = "trips.json"  # sender trips
RX_TRIPS_NAME = "rx_trips.json"  # highest trip each receiver has accepted


def state_dir() -> Path:
    path = Path(os.environ.get("CABINGUARD_STATE_DIR", Path.home() / ".local/state/cabinguard"))
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def load_or_create_key(path: Path, *, length: int) -> bytes:
    """Read a key file, creating it with owner-only permissions on first use.

    The key is written to a private temporary file and linked into place, so a second process
    starting at the same moment either creates the file whole or reads it whole.
    """
    if not path.exists():
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(secrets.token_bytes(length))
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.link(tmp, path)
            except FileExistsError:
                pass  # another process won the race; use its key
        finally:
            os.unlink(tmp)
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        raise PermissionError(f"{path} is readable by group or others (mode {mode:o}); expected 600")
    key = path.read_bytes()
    if len(key) != length:
        raise ValueError(f"{path} holds {len(key)} bytes, expected {length}")
    return key


@contextmanager
def _locked_json(path: Path) -> Iterator[dict]:
    """Read-modify-write of a small JSON file under an exclusive lock, replaced atomically."""
    with open(path.with_suffix(".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            data = json.loads(path.read_text() or "{}") if path.exists() else {}
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path} is corrupt; rotate the keys and delete it") from exc
        before = dict(data)
        yield data
        if data != before:
            tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
            with open(tmp, "w") as handle:
                handle.write(json.dumps(data))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)


def next_trip(name: str, directory: Path | None = None) -> int:
    """Return a trip number higher than any earlier one for this sender name, and persist it."""
    with _locked_json((directory or state_dir()) / TRIPS_NAME) as trips:
        trip = int(trips.get(name, 0)) + 1
        if trip > 0xFFFF:
            raise OverflowError("trip counter exhausted: rotate the key and delete trips.json")
        trips[name] = trip
    return trip


def load_rx_trip(name: str, directory: Path | None = None) -> int:
    """The highest trip this receiver has accepted in any earlier run; 0 if none."""
    with _locked_json((directory or state_dir()) / RX_TRIPS_NAME) as trips:
        return int(trips.get(name, 0))


def save_rx_trip(name: str, trip: int, directory: Path | None = None) -> None:
    """Remember an accepted trip. A lower value than the stored one is ignored."""
    with _locked_json((directory or state_dir()) / RX_TRIPS_NAME) as trips:
        if trip > int(trips.get(name, 0)):
            trips[name] = trip
