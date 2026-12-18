"""Jam's own notes about sessions: one small JSON file per session.

The harness is the source of truth for which sessions exist. This registry only
adds what the harness cannot tell us (today: which sessions jam spawned), keyed
by the harness's short session id. It is disposable: every reader treats a
missing or damaged note as "no note", and only the age of a file decides when it
is swept.

macOS and Linux only (it uses ``fcntl.flock``) and the data directory must be on
a local filesystem, where ``flock`` is reliable. Only ``update`` takes the lock;
reads, ``remove`` and ``prune`` never do, so a hook can call them within a tight
time budget.

The notes directory must be a real directory. A link in its place would carry a
write, a removal or the age sweep to wherever it points, so every method refuses
one with a path-free ``RegistryError`` instead (``files.real_directory``). A
directory that is merely absent is still "no note" and "nothing to prune". The
data directory above it belongs to the platform and is not checked.
"""

from __future__ import annotations

import fcntl
import json
import math
import os
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from .errors import InvalidRequest, RegistryError
from .files import real_directory
from .scope import SCOPES, combined
from .session import is_id

SESSIONS_DIR: Final = "sessions-v1"
LOCK_NAME: Final = "sessions-v1.lock"
STALE_AFTER: Final = 30 * 24 * 3600.0
DEFAULT_LOCK_TIMEOUT: Final = 0.5
MAX_BYTES: Final = 64 * 1024
MAX_GRANTS: Final = 32  # the grants one note lists; a note is bounded by MAX_BYTES and a grant is under 150 bytes
_POLL_SECONDS: Final = 0.01


@dataclass(frozen=True)
class Grant:
    """A widening of a session's scope, made later through `grant` (D21): what it allowed, the short id of the session that made it, and when (epoch seconds)."""

    scope: tuple[str, ...]
    by: str | None
    at: int | None


@dataclass(frozen=True)
class Record:
    spawned: bool = False
    scope: tuple[str, ...] | None = None  # what the spawner gave at spawn; None when it gave none, which is not the same as the empty scope
    grants: tuple[Grant, ...] = ()

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> Record:
        return cls(spawned=raw.get("spawned") is True, scope=_scope_of(raw.get("scope")), grants=_grants_of(raw.get("grants")))

    @property
    def allowed(self) -> tuple[str, ...] | None:
        """What the session may do as far as jam knows: the scope given at spawn together with every grant. None when jam holds neither."""
        if self.scope is None and not self.grants:
            return None
        return combined(self.scope or (), *(grant.scope for grant in self.grants))


def _scope_of(value: object) -> tuple[str, ...] | None:
    """The scope a stored list names, or None for anything that is not a list of distinct words of the vocabulary: a damaged field never widens anything."""
    ok = isinstance(value, list) and len(set(map(str, value))) == len(value) and all(isinstance(word, str) and word in SCOPES for word in value)
    return combined(tuple(value)) if ok else None


def _grants_of(value: object) -> tuple[Grant, ...]:
    entries = (_grant_of(entry) for entry in value[-MAX_GRANTS:]) if isinstance(value, list) else ()
    return tuple(grant for grant in entries if grant is not None)


def _grant_of(entry: object) -> Grant | None:
    scope = _scope_of(entry.get("scope")) if isinstance(entry, dict) else None
    if not scope:
        return None
    by, at = entry.get("by"), entry.get("at")
    return Grant(scope, by if is_id(by) else None, at if isinstance(at, int) and not isinstance(at, bool) else None)


def spawned_marked(raw: dict[str, Any]) -> dict[str, Any]:
    return {**raw, "spawned": True}


def spawn_noted(scope: tuple[str, ...] | None) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """The change that notes a spawn: `spawned`, and the scope given with it, written as an empty list when it is empty.

    A note left under the same short id by an earlier session loses its scope and grants, so a new session
    never inherits what was allowed to another; without a scope none is noted (D21).
    """
    fresh = {} if scope is None else {"scope": list(scope)}
    return lambda raw: {**{key: value for key, value in raw.items() if key not in ("scope", "grants")}, "spawned": True, **fresh}


def grant_added(scope: tuple[str, ...], by: str | None, at: int) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """The change that appends a grant and keeps the newest `MAX_GRANTS` as entries.

    What an older grant allowed is folded into the note's scope instead of being forgotten, so the
    scope a note allows never shrinks when a grant is pushed out of the list.
    """

    def change(raw: dict[str, Any]) -> dict[str, Any]:
        entries = [*_listed(raw.get("grants")), {"scope": list(scope), "by": by, "at": at}]
        kept, folded = entries[-MAX_GRANTS:], entries[:-MAX_GRANTS]
        if not folded:
            return {**raw, "grants": kept}
        base = combined(_scope_of(raw.get("scope")) or (), *(_scope_of(entry.get("scope")) or () for entry in folded if isinstance(entry, dict)))
        return {**raw, "scope": list(base), "grants": kept}

    return change


def _listed(value: object) -> list[Any]:
    return list(value) if isinstance(value, list) else []


def encoded(raw: dict[str, Any]) -> bytes:
    return (json.dumps(raw, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def decoded(data: bytes) -> dict[str, Any] | None:
    """The JSON object in `data`, or None for anything else (damaged, deeply nested, not an object)."""
    try:
        value = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):  # UnicodeDecodeError is a ValueError
        return None
    return value if isinstance(value, dict) else None


def expired(mtime: float, now: float, max_age: float) -> bool:
    """True when a file is older than `max_age`; a modification time in the future never expires."""
    return now - mtime > max_age


class Registry:
    def __init__(self, data_dir: str | os.PathLike[str], lock_timeout: float = DEFAULT_LOCK_TIMEOUT):
        """Remember where the notes live. Does no I/O: directories appear on the first update."""
        if not isinstance(data_dir, (str, os.PathLike)) or not Path(data_dir).is_absolute():
            raise InvalidRequest("the registry data directory must be an absolute path")
        self._root = Path(data_dir)
        self._dir = self._root / SESSIONS_DIR
        self._lock_timeout = _seconds(lock_timeout)

    def record(self, key: str) -> Record | None:
        """The note for `key`, or None when there is none, it is damaged, or the key is not an id.

        An unreadable file (permissions, I/O error) is a RegistryError, not an
        absence, and so is a notes directory that is not a real directory: a
        store that cannot be trusted is not the same as a store with no note in it.
        """
        if not is_id(key):
            return None
        self._checked("read")
        raw = self._loaded(self._path(key))
        return None if raw is None else Record.from_json(raw)

    def update(self, key: str, change: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        """Read the note, apply the pure function `change`, and write the result atomically.

        Unknown keys in the stored note reach `change` untouched, so a newer
        writer's fields survive an older one. Writers should only add their own keys.
        """
        key = self._valid_key(key)
        path = self._path(key)
        try:
            # One call per level: makedirs applies `mode` to the last level only, so
            # the data directory would otherwise follow the umask. Ancestors above it
            # belong to the platform and are left alone.
            for directory in (self._root, self._dir):
                os.makedirs(directory, mode=0o700, exist_ok=True)
        except OSError as exc:
            raise _unavailable("create", exc) from None
        if not real_directory(self._dir):  # makedirs accepts a link to a directory
            raise _not_a_directory("write")
        with self._locked():
            data = encoded(change(dict(self._loaded(path) or {})))
            self._written(key, path, data)

    def remove(self, key: str) -> None:
        """Delete the note if there is one. Takes no lock; a racing update may bring it back, which is harmless."""
        path = self._path(self._valid_key(key))
        self._checked("remove from")
        try:
            os.unlink(path)
        except FileNotFoundError:
            return
        except OSError as exc:
            raise _unavailable("remove from", exc) from None

    def prune(self, max_age: float = STALE_AFTER, now: float | None = None) -> int:
        """Delete notes (and orphaned temp files) older than `max_age`; return how many went."""
        current = time.time() if now is None else now
        self._checked("scan")
        try:
            with os.scandir(self._dir) as scan:
                entries = list(scan)
        except FileNotFoundError:
            return 0
        except OSError as exc:
            raise _unavailable("scan", exc) from None
        return sum(_unlinked(entry.path) for entry in entries if _prunable(entry, current, max_age))

    def _path(self, key: str) -> Path:
        return self._dir / f"{key}.json"

    def _checked(self, action: str) -> None:
        """Refuse, with a RegistryError, a link or anything else standing where the notes directory should be. A directory that is merely absent passes: the caller meets that as "no note"."""
        if not real_directory(self._dir) and os.path.lexists(self._dir):
            raise _not_a_directory(action)

    @staticmethod
    def _valid_key(key: str) -> str:
        if not is_id(key):
            raise InvalidRequest(f"invalid session id: {key!r}")
        return key

    def _loaded(self, path: Path) -> dict[str, Any] | None:
        try:
            with open(path, "rb") as handle:
                data = handle.read(MAX_BYTES + 1)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise _unavailable("read", exc) from None
        return decoded(data) if len(data) <= MAX_BYTES else None

    def _written(self, key: str, path: Path, data: bytes) -> None:
        try:
            fd, temp = tempfile.mkstemp(prefix=f".{key}.", suffix=".tmp", dir=self._dir)
        except OSError as exc:
            raise _unavailable("write", exc) from None
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            os.replace(temp, path)
        except OSError as exc:
            _discarded(temp)
            raise _unavailable("write", exc) from None
        except BaseException:
            _discarded(temp)
            raise

    @contextmanager
    def _locked(self) -> Iterator[None]:
        # A fresh descriptor per call: flock excludes other descriptors even in
        # the same process, which a shared one would not.
        try:
            fd = os.open(self._root / LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
        except OSError as exc:
            raise _unavailable("open the lock of", exc) from None
        try:
            _acquired(fd, time.monotonic() + self._lock_timeout)
            yield
        finally:
            os.close(fd)  # closing releases the lock, also if the holder dies


def _seconds(value: object) -> float:
    """`value` as a finite, non-negative number of seconds; NaN and infinity would never reach a deadline."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidRequest("the lock timeout must be a non-negative number of seconds")
    try:
        seconds = float(value)
    except OverflowError:  # an int too large for a float
        raise InvalidRequest("the lock timeout must be a non-negative number of seconds") from None
    if not math.isfinite(seconds) or seconds < 0:
        raise InvalidRequest("the lock timeout must be a non-negative number of seconds")
    return seconds


def _acquired(fd: int, deadline: float) -> None:
    """Take the exclusive lock, polling until `deadline`. The one imperative loop here:
    flock has no timeout of its own and a blocking wait would hang a hook."""
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise RegistryError("session registry is busy") from None
            time.sleep(_POLL_SECONDS)
        except OSError as exc:
            raise _unavailable("lock", exc) from None


def _prunable(entry: os.DirEntry[str], now: float, max_age: float) -> bool:
    name = entry.name
    is_note = name.endswith(".json") and is_id(name[: -len(".json")])
    is_orphan_temp = name.startswith(".") and name.endswith(".tmp")
    if not (is_note or is_orphan_temp):
        return False
    try:
        info = entry.stat(follow_symlinks=False)
        directory = entry.is_dir(follow_symlinks=False)
    except FileNotFoundError:  # removed since the scan
        return False
    except OSError as exc:
        raise _unavailable("prune", exc) from None
    return not directory and expired(info.st_mtime, now, max_age)


def _unlinked(path: str) -> int:
    try:
        os.unlink(path)
    except FileNotFoundError:
        return 0
    except OSError as exc:
        raise _unavailable("prune", exc) from None
    return 1


def _discarded(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _not_a_directory(action: str) -> RegistryError:
    """A RegistryError for a notes directory that is a link or some other thing than a directory; like the others it names the action and never a path."""
    return RegistryError(f"cannot {action} the session registry: not a directory")


def _unavailable(action: str, exc: OSError) -> RegistryError:
    """A RegistryError that names the action and the OS reason, never a path."""
    return RegistryError(f"cannot {action} the session registry: {exc.strerror or 'OS error'}")
