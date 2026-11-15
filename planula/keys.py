"""Publisher key management: ed25519 keygen + TOFU pinning store.

Design (reference: docs/reference/02-trust-and-manifests.md §3):
- Keys live in ~/.planula/keys/publisher.json (base64 ed25519, chmod 600).
- First use of a publisher pins its public key client-side
  (~/.planula/known_publishers.json); a later mismatch aborts loudly
  (SSH-style TOFU). Deliberate rotation requires --accept-new-key.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import nacl.signing

DEFAULT_DIR = Path(os.environ.get("PLANULA_HOME", str(Path.home() / ".planula")))
KEYS_DIR = DEFAULT_DIR / "keys"
KEY_FILE = KEYS_DIR / "publisher.json"
TOFU_FILE = DEFAULT_DIR / "known_publishers.json"


class KeyMismatchError(Exception):
    """A publisher's key differs from the locally pinned key (possible spoof)."""


def key_id(pubkey_b64: str) -> str:
    """Stable human-checkable fingerprint of a public key."""
    raw = base64.b64decode(pubkey_b64)
    return "ed25519:sha256:" + hashlib.sha256(raw).hexdigest()[:16]


def keygen(key_file: Path = KEY_FILE) -> dict:
    """Generate a new ed25519 publisher keypair and persist it."""
    key_file = Path(key_file)
    key_file.parent.mkdir(parents=True, exist_ok=True)
    sk = nacl.signing.SigningKey.generate()
    record = {
        "algorithm": "ed25519",
        "secret": base64.b64encode(bytes(sk)).decode(),
        "public": base64.b64encode(bytes(sk.verify_key)).decode(),
        "keyId": key_id(base64.b64encode(bytes(sk.verify_key)).decode()),
        "created": datetime.now(timezone.utc).isoformat(),
    }
    key_file.write_text(json.dumps(record, indent=2) + "\n")
    os.chmod(key_file, 0o600)
    return record


def load_publisher(key_file: Path = KEY_FILE) -> dict:
    key_file = Path(key_file)
    if not key_file.exists():
        raise FileNotFoundError(
            f"No publisher key at {key_file}. Run `planula keygen` first."
        )
    return json.loads(key_file.read_text())


def load_signing_key(key_file: Path = KEY_FILE) -> nacl.signing.SigningKey:
    rec = load_publisher(key_file)
    return nacl.signing.SigningKey(base64.b64decode(rec["secret"]))


def _load_tofu(store: Path) -> dict:
    if not Path(store).exists():
        return {}
    try:
        return json.loads(Path(store).read_text())
    except (json.JSONDecodeError, OSError):
        return {}


def pin_publisher(org: str, pubkey_b64: str, store: Path = TOFU_FILE) -> None:
    store = Path(store)
    store.parent.mkdir(parents=True, exist_ok=True)
    known = _load_tofu(store)
    known[org] = {"pubkey": pubkey_b64, "keyId": key_id(pubkey_b64)}
    store.write_text(json.dumps(known, indent=2, sort_keys=True) + "\n")


def get_pinned(org: str, store: Path = TOFU_FILE) -> str | None:
    """Return the pinned pubkey (b64) for org, or None if not pinned."""
    entry = _load_tofu(store).get(org)
    return entry["pubkey"] if entry else None


def verify_or_pin(
    org: str,
    pubkey_b64: str,
    store: Path = TOFU_FILE,
    accept_new_key: bool = False,
) -> None:
    """TOFU check: pin on first use; abort on mismatch unless accepted."""
    store = Path(store)
    pinned = get_pinned(org, store)
    if pinned is None:
        pin_publisher(org, pubkey_b64, store)
        return
    if pinned != pubkey_b64:
        if not accept_new_key:
            raise KeyMismatchError(
                f"Publisher key for '{org}' does not match the pinned key "
                f"(expected {key_id(pinned)}, got {key_id(pubkey_b64)}). "
                "If this is a deliberate rotation, re-run with --accept-new-key."
            )
        pin_publisher(org, pubkey_b64, store)
