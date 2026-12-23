"""Atomic writes and confined path joins.

Every piece of durable state Planula writes — the catalog index, manifests,
revocations, TOFU pins, the publisher key, fastresume blobs — goes through
:func:`atomic_write_*`. A crash or a full disk then leaves the *old* file
intact instead of a truncated one that every reader fails to parse. For
``known_publishers.json`` that difference is a security property: a parse
error used to be swallowed as "no pins yet", which silently re-pinned an
attacker's key over a trusted publisher's.

:func:`safe_join` is the other half: catalog-supplied relative paths are never
trusted. It rejects absolute paths, ``..`` segments, NUL and other control
characters, and any result that resolves outside the root (symlinks included).
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import UTC, datetime
from pathlib import Path


class PathEscapeError(ValueError):
    """A path supplied by a manifest or catalog points outside its root."""


class DuplicateJsonKeyError(ValueError):
    """A JSON object repeated a key; different parsers may pick different values."""


def _unique_json_pairs(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise DuplicateJsonKeyError(f"duplicate JSON key {key!r}")
        out[key] = value
    return out


MAX_JSON_DEPTH = 256


def _reject_deep_json(text: str | bytes) -> None:
    if isinstance(text, (bytes, bytearray)):
        text = bytes(text).decode("utf-8")
    depth = 0
    in_string = False
    escaped = False
    for ch in text:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch in "[{":
            depth += 1
            if depth > MAX_JSON_DEPTH:
                raise ValueError(f"JSON nesting exceeds {MAX_JSON_DEPTH} levels")
        elif ch in "]}":
            depth = max(0, depth - 1)


def loads_json(text: str | bytes):
    """Parse JSON strictly: duplicate keys and recursion bombs are errors.

    Plain ``json.loads`` keeps the last duplicate key. A loader that keeps the
    first would then see a different document from the verifier — the classic
    parser differential. A tiny pre-scan bounds bracket nesting before the
    recursive parser sees it, and ``RecursionError`` is converted to
    ``ValueError`` so every caller's error path stays fail-closed.
    """
    try:
        _reject_deep_json(text)
        return json.loads(text, object_pairs_hook=_unique_json_pairs)
    except RecursionError as e:
        raise ValueError("JSON nesting is too deep") from e


def _check_rel(rel: str) -> Path:
    if not rel:
        raise PathEscapeError("empty path")
    if any(ch == "\x00" or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in rel):
        raise PathEscapeError(f"path contains a control character: {rel!r}")
    p = Path(rel)
    if p.is_absolute() or p.drive:
        raise PathEscapeError(f"absolute paths are not allowed: {rel!r}")
    if any(part == ".." for part in p.parts):
        raise PathEscapeError(f"'..' is not allowed in a relative path: {rel!r}")
    return p


def check_rel(rel: str) -> Path:
    """Validate a relative path lexically (no escape, control characters, etc.)."""
    return _check_rel(rel)


def safe_join(root: Path | str, rel: str, *, must_exist: bool = False) -> Path:
    """Join ``rel`` under ``root``, refusing anything that escapes it."""
    root_path = Path(root).resolve()
    target = (root_path / _check_rel(rel)).resolve()
    if not target.is_relative_to(root_path):
        raise PathEscapeError(f"{rel!r} resolves outside {root_path}")
    if must_exist and not target.exists():
        raise FileNotFoundError(target)
    return target


def is_within(root: Path | str, target: Path | str) -> bool:
    try:
        return Path(target).resolve().is_relative_to(Path(root).resolve())
    except (OSError, TypeError, ValueError):
        # TypeError: a caller passed None or bytes (libtorrent resume data is
        # not always a str). Not inside the root is the safe answer.
        return False


# Reading the umask means setting it to zero for a moment, which is process
# state: two interleaved writers could leave it at 0, and every directory made
# afterwards would be world-writable. One lock, so Planula's own threads never
# interleave (another library still could; that is why the window is two
# syscalls and not a write).
_UMASK_LOCK = threading.Lock()


def _default_mode() -> int:
    """0644 minus the process umask (secrets pass ``mode=0o600`` explicitly)."""
    with _UMASK_LOCK:
        current = os.umask(0)
        os.umask(current)
    return 0o644 & ~current


def _fsync_dir(path: Path) -> None:
    """Make the rename durable; a new file can otherwise vanish on power loss."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:  # pragma: no cover - platform without directory fds
        return
    try:
        os.fsync(fd)
    except OSError:  # pragma: no cover - some filesystems refuse
        pass
    finally:
        os.close(fd)


def atomic_write_bytes(path: Path | str, data: bytes, *, mode: int | None = None) -> Path:
    """Write ``data`` to ``path`` atomically (temp file in the same dir + replace).

    ``mode`` defaults to 0644 minus the umask: catalog files, manifests and
    torrents are meant to be served by a web server or committed to a git
    catalog, so 0600 would quietly break every one of those use cases. Keys and
    tokens pass 0600 explicitly.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, _default_mode() if mode is None else mode)
        os.replace(tmp, path)
        _fsync_dir(path.parent)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def atomic_write_text(
    path: Path | str, text: str, *, mode: int | None = None, encoding: str = "utf-8"
) -> Path:
    return atomic_write_bytes(path, text.encode(encoding), mode=mode)


def atomic_write_json(
    path: Path | str,
    data: object,
    *,
    mode: int | None = None,
    sort_keys: bool = False,
) -> Path:
    text = json.dumps(data, indent=2, sort_keys=sort_keys) + "\n"
    return atomic_write_text(path, text, mode=mode)


def reproducible_timestamp() -> str:
    """ISO-8601 UTC now, or the SOURCE_DATE_EPOCH instant when it is set.

    Anything that ends up inside signed or published bytes has to be
    reproducible, or two people packing the same directory produce different
    bytes and agreement between them stops being evidence. `SOURCE_DATE_EPOCH`
    is the established way to say "pretend it is this moment".
    """
    epoch = os.environ.get("SOURCE_DATE_EPOCH")
    if epoch is None:
        return datetime.now(UTC).isoformat()
    try:
        seconds = int(epoch)
    except ValueError as e:
        raise ValueError(f"SOURCE_DATE_EPOCH is not an integer: {epoch!r}") from e
    return datetime.fromtimestamp(seconds, UTC).isoformat()
