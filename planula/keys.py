"""Publisher key management: ed25519 keygen + TOFU pinning store.

Design (reference: docs/reference/02-trust-and-manifests.md §3):
- Keys live in ~/.planula/keys/publisher.json (base64 ed25519, chmod 600).
- First use of a publisher pins its public key client-side
  (~/.planula/known_publishers.json); a later mismatch aborts loudly
  (SSH-style TOFU). Deliberate rotation requires --accept-new-key.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import stat
import sys
from datetime import UTC, datetime
from pathlib import Path

import nacl.signing

from . import fsutil

try:  # POSIX only; the fallback below keeps the window narrow, not closed
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

DEFAULT_DIR = Path(os.environ.get("PLANULA_HOME", str(Path.home() / ".planula")))
KEYS_DIR = DEFAULT_DIR / "keys"
KEY_FILE = KEYS_DIR / "publisher.json"
TOFU_FILE = DEFAULT_DIR / "known_publishers.json"


def current_home() -> Path:
    """`$PLANULA_HOME`, or `~/.planula`, read at call time.

    Import-time constants are right for a CLI and wrong for a test suite or an
    embedder that switches homes after importing: the process then writes a
    key or a pin into a home the caller is not looking at.
    """
    env = os.environ.get("PLANULA_HOME")
    return Path(env) if env else Path.home() / ".planula"


def _key_file() -> Path:
    """The signing key belonging to the home in force *now*.

    ``KEY_FILE`` is resolved at import. A test suite or an embedding program
    that sets ``PLANULA_HOME`` later would then sign with — and, on first use,
    *create* — the developer's real identity in their real home. The path is
    therefore call-time, like the pin store.
    """
    return current_home() / "keys" / "publisher.json"


def _tofu_file() -> Path:
    """The pin store belonging to the home in force *now*.

    ``TOFU_FILE`` is resolved at import, which is right for a CLI process and
    wrong for anything that sets ``PLANULA_HOME`` later: a test suite, an
    embedding program, a wrapper that switches homes. Pinning into a home the
    caller is not looking at is the one mistake this store cannot recover from
    — the next run sees a pin it never wrote and refuses a genuine publisher.
    """
    return current_home() / "known_publishers.json"


class KeyMismatchError(Exception):
    """A publisher's key differs from the locally pinned key (possible spoof)."""


class FreshnessError(Exception):
    """A pinned publisher's seen release version contradicts this manifest."""


def key_id(pubkey_b64: str) -> str:
    """Stable human-checkable fingerprint of a public key."""
    raw = base64.b64decode(pubkey_b64)
    return "ed25519:sha256:" + hashlib.sha256(raw).hexdigest()[:16]


SAFETY_DIGITS = 24  # 80 bits, six groups of four


def safety_number(pubkey_b64: str) -> str:
    """A 24-digit number a person can read to another person over a call.

    The fingerprint has to survive the channel it is checked over. Hex is
    exact and unreadable; a word list would be nicer and needs 7776 words of
    data this project does not ship. Twenty-four digits carry about 80 bits,
    which is more than the 32 bits a phone call loses to transcription anyway,
    and the comparison is the point: a digest nobody re-checks is theatre.
    """
    raw = base64.b64decode(pubkey_b64)
    n = int.from_bytes(hashlib.sha256(raw).digest()[:10], "big")
    digits = str(n % 10**SAFETY_DIGITS).zfill(SAFETY_DIGITS)
    return " ".join(digits[i : i + 4] for i in range(0, SAFETY_DIGITS, 4))


def load_pins(store: Path | None = None) -> dict:
    """Every pin, as recorded (org -> {pubkey, keyId, pinnedFrom, pinnedAt})."""
    return _load_tofu(_tofu_file() if store is None else Path(store))


def key_id_of(manifest: dict) -> str | None:
    """The key id computed from the manifest's actual pubkey.

    Never trust ``publisher.keyId`` for a security decision: it is a plain
    string in the signed body, and a revoked publisher can re-sign with it
    omitted. Anything that revokes or self-endorses uses this instead.
    """
    pubkey = (manifest.get("publisher") or {}).get("pubkey")
    if not pubkey:
        return None
    try:
        return key_id(pubkey)
    except (ValueError, TypeError):
        return None


def keygen(key_file: Path | None = None) -> dict:
    """Generate a new ed25519 publisher keypair and persist it.

    Created with ``O_EXCL`` and mode 0600 so the secret is never briefly
    world-readable and two racing processes can't overwrite each other.
    """
    key_file = Path(key_file) if key_file is not None else _key_file()
    key_file.parent.mkdir(parents=True, exist_ok=True)
    sk = nacl.signing.SigningKey.generate()
    record = {
        "algorithm": "ed25519",
        "secret": base64.b64encode(bytes(sk)).decode(),
        "public": base64.b64encode(bytes(sk.verify_key)).decode(),
        "keyId": key_id(base64.b64encode(bytes(sk.verify_key)).decode()),
        "created": datetime.now(UTC).isoformat(),
    }
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    fd = os.open(key_file, flags, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(record, indent=2) + "\n")
            f.flush()
            os.fsync(f.fileno())
    except BaseException:
        try:
            key_file.unlink()
        except OSError:
            pass
        raise
    return record


def _tighten_key_mode(key_file: Path) -> None:
    """A signing key another local user can read is not a secret.

    Mirrors the token path: fix the mode and say so rather than refusing to
    sign, because failing here breaks every publish for a permissions slip
    that chmod repairs. Windows has no POSIX mode bits to check.
    """
    if os.name != "posix":
        return
    try:
        mode = stat.S_IMODE(key_file.stat().st_mode)
    except OSError:
        return
    if not mode & 0o077:
        return
    try:
        os.chmod(key_file, 0o600)
    except OSError as e:
        raise FileNotFoundError(
            f"publisher key {key_file} is readable by other users (mode {mode:04o}) "
            f"and could not be tightened: {e} — run `chmod 600 {key_file}`"
        ) from e
    print(
        f"planula: tightened {key_file} from {mode:04o} to 0600 — a signing key "
        "readable by another local user is not a secret",
        file=sys.stderr,
        flush=True,
    )


def load_publisher(key_file: Path | None = None) -> dict:
    key_file = Path(key_file) if key_file is not None else _key_file()
    if not key_file.exists():
        raise FileNotFoundError(f"No publisher key at {key_file}. Run `planula keygen` first.")
    _tighten_key_mode(key_file)
    return fsutil.loads_json(key_file.read_text())


def load_signing_key(key_file: Path | None = None) -> nacl.signing.SigningKey:
    rec = load_publisher(key_file)
    return nacl.signing.SigningKey(base64.b64decode(rec["secret"]))


def _load_tofu(store: Path) -> dict:
    """Read the pin store. A corrupt store is a hard error, never "empty".

    Silently treating an unreadable store as ``{}`` would forget every pin and
    re-pin whoever signs next — the one failure mode TOFU exists to prevent.
    A *missing* file is the legitimate "nothing pinned yet" case; an existing
    file that is empty, unparseable or not an object is a refusal.
    """
    path = Path(store)
    if not path.exists():
        return {}
    try:
        text = path.read_text()
    except OSError as e:
        raise KeyMismatchError(
            f"pin store {path} could not be read ({e}) — refusing to continue with no "
            "pins; restore it from backup, or delete it deliberately to re-pin every "
            "publisher"
        ) from e
    if not text.strip():
        raise KeyMismatchError(
            f"pin store {path} is empty — refusing to treat it as 'no pins', because "
            "that would silently re-pin whoever signs next. Restore it from backup, or "
            f"delete {path} deliberately if you accept re-pinning every publisher."
        )
    try:
        data = fsutil.loads_json(text)
    except ValueError as e:
        raise KeyMismatchError(
            f"pin store {path} is corrupt ({e}) — restore it from backup, or delete it "
            "deliberately to re-pin every publisher"
        ) from e
    if not isinstance(data, dict):
        raise KeyMismatchError(
            f"pin store {path} is not a JSON object — restore it from backup, or delete "
            "it deliberately to re-pin every publisher"
        )
    return data


@contextlib.contextmanager
def _pin_lock(store: Path):
    """Serialise pin-store read-modify-write across processes.

    Two concurrent `planula get` runs used to race: both read the store, both
    write, and the last writer dropped the other's pin from disk (the pin was
    still enforced by the in-memory check, but a later run would re-pin it).
    A sidecar lock file is flock'd where the platform offers it; elsewhere the
    window is still narrowed to load-immediately-before-write.
    """
    if fcntl is None:  # pragma: no cover - Windows
        yield
        return
    lock_path = store.with_name(store.name + ".lock")
    with contextlib.ExitStack() as stack:
        try:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            fh = stack.enter_context(lock_path.open("a+"))
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        except OSError:
            # A read-only home is not a reason to refuse to pin; atomic_write_*
            # still keeps the file itself consistent.
            yield
            return
        try:
            yield
        finally:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass


def _record_pin(
    known: dict,
    org: str,
    pubkey_b64: str,
    source: str | None = None,
    *,
    model_id: str | None = None,
    version: int | None = None,
    manifest_digest: str | None = None,
) -> None:
    """Write one pin, remembering where the trust came from.

    ``source`` is forensic, not a control: first contact is unauthenticated by
    definition, so a human has to be able to see afterwards *which* catalog
    chose the key they trusted. It is recorded and never compared — a pack
    fetched from a mirror must keep working.

    A fresh pin (first contact or an accepted rotation) starts a fresh version
    history: rotating the key is the user's explicit reset of the trust anchor.
    """
    entry = {
        "pubkey": pubkey_b64,
        "keyId": key_id(pubkey_b64),
        "pinnedAt": datetime.now(UTC).isoformat(),
    }
    if source:
        entry["pinnedFrom"] = str(source)
    if model_id is not None and version is not None:
        entry["versions"] = {
            model_id: {"version": version, "manifestDigest": manifest_digest},
        }
    known[org] = entry


def _versions_for(entry: dict, org: str, store: Path) -> dict:
    """The pin's seen-version map. A malformed map fails closed.

    Forgetting a high-water mark would make a replay of any older manifest
    look like first sight, so a corrupt history is treated like a corrupt pin,
    not as "no versions yet".
    """
    versions = entry.get("versions")
    if versions is None:
        return {}
    if not isinstance(versions, dict):
        raise FreshnessError(
            f"pin store {store} has malformed version history for '{org}' — restore it "
            "from backup, or delete it deliberately to re-pin every publisher"
        )
    return versions


def pin_publisher(org: str, pubkey_b64: str, store: Path | None = None) -> None:
    """Record a trusted pubkey for ``org`` (atomic + 0600).

    The read and the write both happen under the store lock, so a concurrent
    pin for a different org cannot be lost between them.
    """
    store = _tofu_file() if store is None else Path(store)
    with _pin_lock(store):
        known = _load_tofu(store)
        _record_pin(known, org, pubkey_b64)
        fsutil.atomic_write_json(store, known, mode=0o600, sort_keys=True)


def get_pinned(org: str, store: Path | None = None) -> str | None:
    """Return the pinned pubkey (b64) for org, or None if not pinned."""
    store = _tofu_file() if store is None else Path(store)
    entry = _load_tofu(store).get(org)
    if entry is None:
        return None
    if not isinstance(entry, dict) or not isinstance(entry.get("pubkey"), str):
        raise KeyMismatchError(
            f"pin store {store} has a malformed entry for '{org}' — restore it from "
            "backup, or delete it deliberately to re-pin every publisher"
        )
    return entry["pubkey"]


def _advance_version(
    entry: dict,
    org: str,
    store: Path,
    *,
    model_id: str,
    version: int | None,
    manifest_digest: str | None,
) -> bool:
    """Check the per-model high-water mark; return True if the store changed.

    A publisher signs a monotonically increasing ``version`` with each release.
    Remembering the highest version this machine has seen from the pinned key
    refuses a mirror replaying an older signed manifest (rollback) and rejects
    a pre-freshness manifest once a versioned one has been seen. The record
    also binds the version to ``manifestDigest``, so two different manifests
    claiming the same version are refused as substitution.
    """
    if version is not None and (type(version) is not int or version < 1):
        raise FreshnessError(f"manifest version for {model_id!r} is not a positive integer")
    versions = _versions_for(entry, org, store)
    record = versions.get(model_id)
    if record is not None:
        if not isinstance(record, dict):
            raise FreshnessError(
                f"pin store {store} has malformed version history for {model_id!r} "
                f"(publisher '{org}') — restore it from backup, or delete the pin "
                "deliberately"
            )
        seen_version = record.get("version")
        if type(seen_version) is not int or seen_version < 1:
            raise FreshnessError(
                f"pin store {store} has a malformed version for {model_id!r} "
                f"(publisher '{org}') — restore it from backup, or delete the pin "
                "deliberately"
            )
        seen_digest = record.get("manifestDigest")
        if seen_digest is not None and not isinstance(seen_digest, str):
            raise FreshnessError(
                f"pin store {store} has a malformed manifest digest for {model_id!r} "
                f"(publisher '{org}') — restore it from backup, or delete the pin "
                "deliberately"
            )
        if version is None:
            raise FreshnessError(
                f"rollback refused: {org} published {model_id} at version {seen_version}, "
                "but this manifest carries no version/expires — a pre-freshness manifest "
                "cannot be ordered against a release already seen"
            )
        if version < seen_version:
            raise FreshnessError(
                f"rollback refused: {org} published {model_id} at version {seen_version}, "
                f"but this manifest offers version {version}"
            )
        if version == seen_version:
            if seen_digest and manifest_digest and seen_digest != manifest_digest:
                raise FreshnessError(
                    f"manifest substitution refused: {model_id} version {version} was "
                    f"already seen with manifestDigest {seen_digest}; this manifest "
                    f"hashes to {manifest_digest}"
                )
            if manifest_digest and seen_digest is None:
                record["manifestDigest"] = manifest_digest
                return True
            return False
        versions[model_id] = {"version": version, "manifestDigest": manifest_digest}
        entry["versions"] = versions
        return True
    if version is not None:
        versions[model_id] = {"version": version, "manifestDigest": manifest_digest}
        entry["versions"] = versions
        return True
    return False


def verify_or_pin(
    org: str,
    pubkey_b64: str,
    store: Path | None = None,
    accept_new_key: bool = False,
    source: str | None = None,
    model_id: str | None = None,
    version: int | None = None,
    manifest_digest: str | None = None,
) -> str:
    """TOFU check: pin on first use; abort on mismatch unless accepted.

    Returns ``"pinned"``, ``"unchanged"`` or ``"rotated"`` so a caller can say
    that a trust anchor moved; a silent re-pin printed the same line as a
    routine success. The read, decision and write happen under one lock so two
    racing processes cannot each pin a different key for the same org.

    ``source`` names where the manifest came from and is stored with the pin.
    That is the one thing TOFU cannot decide for you: on first contact whatever
    served the pack also chose the key, so the record has to say who that was.

    When ``model_id`` is supplied the pin also remembers the highest signed
    ``version`` seen for that model, so an older manifest replayed by a mirror
    is refused. ``accept_new_key`` resets that history because the user
    explicitly replaced the trust anchor.
    """
    if not isinstance(org, str) or not org.strip():
        # The pin key is a name, not a value: None used to become a dict key
        # that JSON turns into the string "null", so the pin never matched
        # again and every manifest with a null org read as first contact.
        raise KeyMismatchError("cannot pin a publisher with an empty org name")
    store = _tofu_file() if store is None else Path(store)
    with _pin_lock(store):
        known = _load_tofu(store)
        entry = known.get(org)
        pinned = entry.get("pubkey") if isinstance(entry, dict) else None
        if entry is not None and not isinstance(pinned, str):
            # A malformed entry must never be silently replaced by whoever
            # signs next — that is the re-pin attack with extra steps.
            raise KeyMismatchError(
                f"pin store {store} has a malformed entry for '{org}' — restore it from "
                "backup, or delete it deliberately to re-pin every publisher"
            )
        if pinned is None:
            _record_pin(
                known,
                org,
                pubkey_b64,
                source,
                model_id=model_id,
                version=version,
                manifest_digest=manifest_digest,
            )
            fsutil.atomic_write_json(store, known, mode=0o600, sort_keys=True)
            return "pinned"
        if pinned != pubkey_b64:
            if not accept_new_key:
                raise KeyMismatchError(
                    f"Publisher key for '{org}' does not match the pinned key "
                    f"(expected {key_id(pinned)}, got {key_id(pubkey_b64)}). "
                    "If this is a deliberate rotation, re-run with --accept-new-key."
                )
            _record_pin(
                known,
                org,
                pubkey_b64,
                model_id=model_id,
                version=version,
                manifest_digest=manifest_digest,
            )
            fsutil.atomic_write_json(store, known, mode=0o600, sort_keys=True)
            return "rotated"
        if model_id is not None and _advance_version(
            entry,
            org,
            store,
            model_id=model_id,
            version=version,
            manifest_digest=manifest_digest,
        ):
            fsutil.atomic_write_json(store, known, mode=0o600, sort_keys=True)
    return "unchanged"
