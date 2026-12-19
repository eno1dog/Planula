"""Signed manifests: the trust root for Planula releases.

A manifest binds a model release (file set + hashes) to a publisher's
ed25519 key and to the BitTorrent swarm (magnet). Two payloads are signed
for defense in depth (reference: docs/reference/02-trust-and-manifests.md §7):

1. The JCS-canonical (RFC 8785) JSON manifest with signature fields removed.
2. A sha256sum-style text manifest ("<sha256>  <path>" per line, sorted
   lexicographically) — verifiable with plain `sha256sum -c` tooling.

`revision` = sha256(sums text)[0:16]; it doubles as the HF-cache snapshot id,
so identical weights land in the same cache slot on every machine. File paths
are validated in `check_shape`, which is what keeps that digest injective: a
path containing a newline would otherwise forge a different file list.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import rfc8785
from nacl.exceptions import BadSignatureError
from nacl.signing import SigningKey, VerifyKey

from . import fsutil
from . import keys as _keys
from .keys import KeyMismatchError, key_id, verify_or_pin  # noqa: F401 (re-export)

DEFAULT_FRESHNESS_DAYS = 90

# One place decides what a model id may look like. It is used as a single path
# component (`org/name` -> `org__name`) in the downloads dir, the catalog and
# the HF cache, so it must not be able to smuggle separators of any kind.
MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")
# A file digest is compared against re-hashed bytes and used as a path
# component; lowercase hex is the only form either of those accepts.
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def check_rel_path(path: str) -> str | None:
    """Return why `path` is not a safe relative payload path, else None.

    `safe_join` stops an escape at read time; this stops the *bytes* early,
    because `revision` is a digest of the sha256sum text and a path containing
    a newline can be made to collide with a different file list. Control
    characters, backslashes, drive letters and leading separators are the
    whole of the attack surface here.
    """
    if not path or path != path.strip():
        return "empty or padded path"
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in path):
        return "control character"
    if "\\" in path or ":" in path:
        return "backslash or drive letter"
    if path.startswith("/"):
        return "absolute path"
    parts = path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return "empty, '.' or '..' segment"
    return None


def check_webseed(url: str) -> str | None:
    """Return why ``url`` is not an acceptable webseed, else None.

    A webseed is fetched as ``<url>/<path>`` with Range semantics, so it must be
    an absolute http(s) URL with a host and no credentials in it: ``file:``,
    ``ftp:`` and ``data:`` are not webseeds, and ``http://key@host/`` would make
    every client send a secret. The check is deliberately offline (no DNS):
    a manifest has to validate on a machine with no network, and whether an
    address is private is the *fetch* strategy's question, not the shape's.
    IP literals are fine — a LAN mirror is a legitimate webseed; refusing to
    fetch one is what ``--allow-private-webseeds`` controls.
    """
    if not url or url != url.strip() or any(ch.isspace() or ord(ch) < 0x21 for ch in url):
        return "empty or padded URL"
    try:
        parts = urlsplit(url)
        # `.port` is what validates the port; `.hostname` alone does not.
        _ = parts.port
    except ValueError as e:
        return f"not a URL ({e})"
    if parts.scheme not in ("http", "https"):
        return "not an http(s) URL"
    if not parts.hostname:
        return "no host"
    if parts.username is not None or parts.password is not None:
        return "URL contains credentials"
    return None


# --- file classification ----------------------------------------------------

EXEC_RISK_EXTENSIONS = {
    ".bin",
    ".pt",
    ".ckpt",
    ".pth",
    ".pkl",
    ".pickle",
    ".joblib",
    ".msgpack",
    ".h5",
    ".hdf5",
    # Keras 3's `.keras` is a zip whose config can carry a Lambda layer, and a
    # `.model`/`.sav` is a framework serialization that reconstitutes code. The
    # blocklist named only the pickle spellings, so these passed the suite in
    # silence — and, without a deep check for them, nothing else looked.
    ".keras",
    ".model",
    ".sav",
}

# Protocol-level license gate (reference: docs/reference/02 §4, mt PROTOCOL.md)
SPDX_ALLOWLIST = {
    "Apache-2.0",
    "MIT",
    "BSD-2-Clause",
    "BSD-3-Clause",
    "CC-BY-4.0",
    "CC-BY-SA-4.0",
    "CC0-1.0",
    "OpenRAIL-permissive",
}
# Redistributable subject to mechanical conditions (license copy + notice file
# in payload). Requires --allow-restricted at pack time.
RESTRICTED_LICENSES = {
    "Llama-Community-License",
    "Llama-2-Community-License",
    "Gemma-Terms-of-Use",
    "Qwen-License",
}


class ManifestError(Exception):
    pass


class VerificationError(ManifestError):
    pass


class FreshnessError(VerificationError):
    """A manifest is expired, rolled back, or reuses a seen release version."""


def classify_file(path: str) -> tuple[str, bool]:
    """Return (format, exec_risk) for a file path."""
    ext = Path(path).suffix.lower()
    if ext == ".safetensors":
        return "safetensors", False
    if ext == ".gguf":
        return "gguf", False
    if ext == ".json":
        return "json", False
    if ext in {".md", ".txt", ".license", ".notice"} or path.upper() in {
        "LICENSE",
        "NOTICE",
        "README",
    }:
        return "text", False
    if ext in EXEC_RISK_EXTENSIONS:
        return "pickle", True  # arbitrary code execution on load
    return ext.lstrip(".") or "binary", False


def sha256_file(path: Path | str, chunk_size: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def scan_files(content: Path) -> list[Path]:
    """All files under a content path (or the single file), sorted."""
    content = Path(content)
    if content.is_file():
        return [content]
    return sorted(p for p in content.rglob("*") if p.is_file())


def build_file_entries(content: Path, torrent_name: str) -> list[dict]:
    """Manifest file entries mirroring the torrent layout exactly.

    Directory content packs as <dirname>/<relpath>; a single file packs flat
    as its basename (libtorrent single-file torrents have no wrapper dir).
    """
    content = Path(content).resolve()
    if content.is_file():
        rels = [Path(content.name)]
        paths = [content]
    else:
        paths = scan_files(content)
        rels = [Path(torrent_name) / p.relative_to(content) for p in paths]
    entries = []
    for rel, p in zip(rels, paths, strict=True):
        fmt, risk = classify_file(rel.name)
        entries.append(
            {
                # Manifest paths are the signed bytes, so they are always
                # forward-slashed: str(Path) on Windows yields "a\\b", which
                # check_rel_path rejects and which would not match the torrent
                # file list on any platform.
                "path": rel.as_posix(),
                "size": p.stat().st_size,
                "sha256": sha256_file(p),
                "format": fmt,
                "execRisk": risk,
            }
        )
    return entries


def sums_text(files: list[dict]) -> str:
    """The sha256sum-style signed payload, one '<sha256>  <path>' line each.

    Sorted by the whole line (not by path) so the output is exactly what
    `sha256sum` prints for the same tree, and stable across filesystems.
    """
    lines = sorted(f"{f['sha256']}  {f['path']}" for f in files)
    return "\n".join(lines) + "\n"


def revision_for(files: list[dict]) -> str:
    return hashlib.sha256(sums_text(files).encode()).hexdigest()[:16]


def manifest_digest(manifest: dict) -> str:
    """Full 256-bit identity of the signed body.

    `revision` is 64 bits because it is a directory name; that is enough for a
    cache slot and not enough for an identity an adversary could try to grind
    (2^32 work). This digest covers every field the signature covers, so two
    manifests that differ anywhere — including `createdAt` — differ here too,
    and a mirror that serves the wrong one is caught even if it keeps the
    revision.
    """
    payload = {k: v for k, v in manifest.items() if k not in ("signatures", "manifestDigest")}
    return hashlib.sha256(rfc8785.dumps(payload)).hexdigest()


def _created_at() -> str:
    """`createdAt`, honouring SOURCE_DATE_EPOCH (see `fsutil`)."""
    try:
        return fsutil.reproducible_timestamp()
    except ValueError as e:
        raise ManifestError(str(e)) from e


def _now() -> datetime:
    """Current UTC time, in one place so tests can reason about expiration."""
    return datetime.now(UTC)


def parse_timestamp(value: str) -> datetime:
    """Parse an ISO-8601 timestamp that must carry a timezone offset.

    A naive timestamp is a different instant on every machine; freshness
    decisions cannot rest on one.
    """
    if not isinstance(value, str) or not value.strip():
        raise ValueError("not an ISO-8601 timestamp")
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as e:
        raise ValueError(str(e)) from e
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("timestamp has no timezone offset")
    return dt.astimezone(UTC)


def build_manifest(
    *,
    model_id: str,
    files: list[dict],
    license_spdx: str,
    magnet: str | None = None,
    torrent_url: str | None = None,
    webseeds: list[str] | None = None,
    description: str = "",
    base_model: str | None = None,
    org: str | None = None,
    publisher_pubkey_b64: str | None = None,
    allow_restricted: bool = False,
    upstream: dict | None = None,
    version: int | None = None,
    expires: str | None = None,
    freshness_days: int | None = None,
) -> dict:
    if "/" not in model_id:
        raise ManifestError(f"model id must look like org/name, got {model_id!r}")
    if org is None:
        # The org prefix is the publisher's namespace, so it *is* the org. A
        # default of "local" made every unnamed publisher share one TOFU pin
        # and let any manifest claim any org.
        org = model_id.split("/", 1)[0]
    if license_spdx not in SPDX_ALLOWLIST:
        if license_spdx in RESTRICTED_LICENSES:
            if not allow_restricted:
                raise ManifestError(
                    f"{license_spdx} is redistributable only with conditions; "
                    "pass --allow-restricted and ensure LICENSE/NOTICE files are "
                    "included in the payload."
                )
        else:
            raise ManifestError(f"license {license_spdx!r} is not on the allowlist")
    created_at = _created_at()
    freshness: dict = {}
    if version is not None or expires is not None or freshness_days is not None:
        if version is None:
            raise ManifestError("freshness requires a release version")
        if type(version) is not int or version < 1:
            raise ManifestError("version must be a positive integer")
        if expires is not None and freshness_days is not None:
            raise ManifestError("pass expires or freshness_days, not both")
        created_dt = parse_timestamp(created_at)
        if expires is None:
            days = DEFAULT_FRESHNESS_DAYS if freshness_days is None else freshness_days
            if type(days) is not int or days < 1:
                raise ManifestError("freshness_days must be a positive integer")
            try:
                expires_dt = created_dt + timedelta(days=days)
            except OverflowError as e:
                raise ManifestError("freshness_days is out of range") from e
        else:
            try:
                expires_dt = parse_timestamp(expires)
            except ValueError as e:
                raise ManifestError(f"expires is not a valid ISO-8601 timestamp: {e}") from e
            if expires_dt <= created_dt:
                raise ManifestError("expires must be later than createdAt")
        freshness = {"version": version, "expires": expires_dt.isoformat()}

    manifest = {
        "schemaVersion": 1,
        "modelId": model_id,
        "revision": revision_for(files),
        "description": description,
        "baseModel": base_model,
        # Only present when the payload came from a named upstream revision.
        # A pack of a local directory has nothing to bind to, and inventing a
        # field would be a claim about provenance nobody made.
        **({"upstream": upstream} if upstream else {}),
        # "redistributable" means unconditionally so; a restricted license
        # that the publisher opted into is recorded as conditional, not as a
        # blanket grant the publisher cannot make.
        "license": {
            "spdx": license_spdx,
            "redistributable": license_spdx not in RESTRICTED_LICENSES,
        },
        "files": files,
        "magnet": magnet,
        "torrentUrl": torrent_url,
        "webseeds": webseeds or [],
        "publisher": {
            "org": org,
            "keyId": key_id(publisher_pubkey_b64) if publisher_pubkey_b64 else None,
            "pubkey": publisher_pubkey_b64,
        },
        "createdAt": created_at,
        **freshness,
        "manifestDigest": None,  # filled below; excluded from its own input
    }

    manifest["manifestDigest"] = manifest_digest(manifest)
    return manifest


# --- signing & verification -------------------------------------------------


def _canonical_bytes(manifest: dict) -> bytes:
    payload = {k: v for k, v in manifest.items() if k != "signatures"}
    return rfc8785.dumps(payload)


def sign_manifest(manifest: dict, signing_key: SigningKey) -> dict:
    """Sign the canonical JSON and the sums text; fills manifest['signatures'].

    The identity digest is stamped here as well, not only in ``build_manifest``:
    a caller that edits a field and re-signs (a test wiring in a webseed, an
    operator fixing a description) would otherwise ship a valid signature over
    a body that contradicts its own digest.
    """
    manifest["manifestDigest"] = manifest_digest(manifest)
    canonical = _canonical_bytes(manifest)
    sums = sums_text(manifest["files"]).encode()
    manifest["signatures"] = {
        "manifest": base64.b64encode(signing_key.sign(canonical).signature).decode(),
        "sums": base64.b64encode(signing_key.sign(sums).signature).decode(),
    }
    return manifest


def check_shape(manifest: dict) -> None:
    """Reject malformed manifests before anything reads them.

    Every field here is attacker-controlled input until the signature passes,
    so a wrong type must be a clean refusal, never a TypeError halfway down a
    security check (a crash is not a verdict).
    """
    if not isinstance(manifest, dict):
        raise VerificationError("manifest is not a JSON object")
    version = manifest.get("schemaVersion")
    # `True == 1` in Python, so a bool passed `!= 1`. A version is an int.
    if type(version) is not int or version != 1:
        raise VerificationError(f"unsupported manifest schemaVersion {version!r}")
    model_id = manifest.get("modelId")
    if not isinstance(model_id, str) or not model_id:
        raise VerificationError("manifest has no modelId")
    if not MODEL_ID_RE.match(model_id):
        raise VerificationError(f"manifest modelId is not org/name: {model_id!r}")
    if not isinstance(manifest.get("revision"), str):
        raise VerificationError("manifest has no revision")
    version = manifest.get("version")
    expires = manifest.get("expires")
    if version is None:
        if expires is not None:
            raise VerificationError("manifest has expires without version")
    else:
        if type(version) is not int or version < 1:
            raise VerificationError("manifest version is not a positive integer")
        if not isinstance(expires, str):
            raise VerificationError("manifest version has no expires timestamp")
        try:
            parse_timestamp(expires)
        except ValueError as e:
            raise VerificationError(
                f"manifest expires is not an ISO-8601 timestamp with timezone: {e}"
            ) from e
    upstream = manifest.get("upstream")
    if upstream is not None:
        if not isinstance(upstream, dict):
            raise VerificationError("manifest upstream is not an object")
        repo = upstream.get("repoId")
        if not isinstance(repo, str) or not MODEL_ID_RE.match(repo):
            raise VerificationError(f"manifest upstream.repoId is not org/name: {repo!r}")
        commit = upstream.get("commit")
        if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise VerificationError("manifest upstream.commit is not a 40-hex git sha")
        rel = upstream.get("path", "")
        if not isinstance(rel, str):
            raise VerificationError("manifest upstream.path is not a string")
        if rel:
            bad = check_rel_path(rel)
            if bad:
                raise VerificationError(f"manifest upstream.path {rel!r}: {bad}")
    digest = manifest.get("manifestDigest")
    if digest is not None and (not isinstance(digest, str) or not SHA256_RE.match(digest)):
        raise VerificationError("manifest manifestDigest is not a lowercase hex sha256")
    license_ = manifest.get("license")
    if not isinstance(license_, dict) or not isinstance(license_.get("spdx"), str):
        raise VerificationError("manifest has no usable license.spdx")
    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        raise VerificationError("manifest has no file list")
    seen: set[str] = set()
    for f in files:
        if not isinstance(f, dict):
            raise VerificationError("manifest file entry is not an object")
        if not isinstance(f.get("path"), str) or not f["path"]:
            raise VerificationError("manifest file entry has no path")
        bad = check_rel_path(f["path"])
        if bad:
            raise VerificationError(f"manifest file path {f['path']!r}: {bad}")
        if f["path"] in seen:
            raise VerificationError(f"manifest file list repeats {f['path']!r}")
        seen.add(f["path"])
        size = f.get("size")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise VerificationError(f"manifest file {f['path']!r} has no integer size")
        digest = f.get("sha256")
        if not isinstance(digest, str) or not SHA256_RE.match(digest):
            raise VerificationError(f"manifest file {f['path']!r} has no lowercase hex sha256")
    webseeds = manifest.get("webseeds", [])
    if not isinstance(webseeds, list) or any(not isinstance(w, str) for w in webseeds):
        raise VerificationError("manifest webseeds is not a list of strings")
    for url in webseeds:
        bad = check_webseed(url)
        if bad:
            raise VerificationError(f"manifest webseed {url!r}: {bad}")
    for key in ("magnet", "torrentUrl"):
        if manifest.get(key) is not None and not isinstance(manifest[key], str):
            raise VerificationError(f"manifest {key} is not a string")
    publisher = manifest.get("publisher")
    if not isinstance(publisher, dict):
        raise VerificationError("manifest has no publisher block")
    # org is the TOFU pin key, so it has to be a real, non-empty name. `null`
    # used to be allowed and became the Python dict key None, which no JSON
    # store can round-trip: every later manifest looked like first contact.
    org = publisher.get("org")
    if not isinstance(org, str) or not org.strip():
        raise VerificationError("manifest publisher.org is not a non-empty string")
    # The org prefix of modelId is the publisher's namespace. Anything else is
    # a manifest for one org signed by a key that says it is another: on first
    # contact the unsigned index chose which model to fetch, and this is what
    # stops it from also choosing whose name the bytes are installed under.
    if org != model_id.split("/", 1)[0]:
        raise VerificationError(
            f"manifest publisher.org {org!r} does not match the org in modelId "
            f"{model_id!r} — a publisher signs its own namespace, not someone else's"
        )
    if not isinstance(publisher.get("pubkey"), str) or not publisher["pubkey"]:
        raise VerificationError("manifest has no publisher pubkey")
    sigs = manifest.get("signatures")
    if (
        not isinstance(sigs, dict)
        or not isinstance(sigs.get("manifest"), str)
        or not isinstance(sigs.get("sums"), str)
    ):
        raise VerificationError("manifest signatures are malformed")


def verify_manifest(
    manifest: dict,
    *,
    tofu: bool = True,
    accept_new_key: bool = False,
    tofu_store=None,
    tofu_source: str | None = None,
) -> dict:
    """Verify both signatures; optionally run the TOFU pin check.

    Returns {"verified": True, "publisher": org, "keyId": ...}.
    Raises VerificationError / KeyMismatchError on any failure.
    """
    check_shape(manifest)
    version = manifest.get("version")
    expires = manifest.get("expires")
    publisher = manifest["publisher"]
    pubkey_b64 = publisher.get("pubkey")
    if not pubkey_b64:
        raise VerificationError("manifest has no publisher pubkey")
    try:
        verify_key = VerifyKey(base64.b64decode(pubkey_b64))
    except Exception as e:  # noqa: BLE001
        raise VerificationError(f"bad publisher pubkey: {e}") from e

    sigs = manifest["signatures"]
    canonical = _canonical_bytes(manifest)
    sums = sums_text(manifest["files"]).encode()
    try:
        verify_key.verify(canonical, base64.b64decode(sigs["manifest"]))
        verify_key.verify(sums, base64.b64decode(sigs["sums"]))
    except (KeyError, BadSignatureError, ValueError) as e:
        raise VerificationError(f"signature verification failed: {e}") from e

    # The revision is a directory name downstream (HF cache) and an identity
    # for endorsements. It must be the hash of the signed file list, or a
    # manifest could name an arbitrary path (../../..) as its revision.
    expected_revision = revision_for(manifest["files"])
    if manifest.get("revision") != expected_revision:
        raise VerificationError(
            f"revision mismatch: manifest says {manifest.get('revision')!r}, "
            f"file list hashes to {expected_revision}"
        )

    # The full-strength identity, recomputed from the signed body. A manifest
    # without one predates this field; one with a wrong value is not the
    # manifest its own digest describes.
    stored_digest = manifest.get("manifestDigest")
    if stored_digest is not None:
        actual = manifest_digest(manifest)
        if stored_digest != actual:
            raise VerificationError(
                f"manifest digest mismatch: says {stored_digest}, body hashes to {actual}"
            )

    # keyId consistency
    expected = key_id(pubkey_b64)
    if publisher.get("keyId") and publisher["keyId"] != expected:
        raise VerificationError(
            f"keyId mismatch: manifest says {publisher['keyId']}, pubkey hashes to {expected}"
        )

    # Signed freshness: an expired manifest is refused even with a valid
    # signature, so a mirror that keeps serving an old release (or a publisher
    # that stops publishing) cannot freeze a client forever. This runs before
    # pinning so a rejected manifest cannot become trust on first contact.
    if expires is not None:
        expires_dt = parse_timestamp(expires)
        now = _now()
        if now > expires_dt:
            raise FreshnessError(
                f"manifest expired at {expires} (now {now.isoformat(timespec='seconds')}) — "
                "the publisher freshness window has passed; ask for a current manifest"
            )

    # Only now, with a signature over a self-consistent, current manifest, may
    # a first contact be recorded. Pinning earlier let a manifest that fails
    # its own revision, keyId or freshness check leave the attacker's key in
    # the store, which then rejected every genuine manifest from that org.
    pin_status = None
    if tofu:
        try:
            pin_status = verify_or_pin(
                publisher["org"],
                pubkey_b64,
                accept_new_key=accept_new_key,
                source=tofu_source,
                model_id=manifest["modelId"],
                version=version,
                manifest_digest=manifest_digest(manifest),
                **({} if tofu_store is None else {"store": tofu_store}),
            )
        except _keys.FreshnessError as e:
            raise FreshnessError(str(e)) from e
    return {
        "verified": True,
        "publisher": publisher["org"],
        "keyId": expected,
        "tofu": pin_status,
        "version": version,
        "expires": expires,
    }


def verify_directory(dir_path: Path, manifest: dict, *, allow_extra: bool = False) -> list[str]:
    """Re-hash every manifest file under dir and fail on anything else.

    Paths are relative to the torrent name, which is the top-level dir. The
    check is fail-closed in three ways a signature alone cannot cover:

    - a path that escapes the download root (`..`, absolute, symlink) is a
      mismatch, not a file to read;
    - symlinked payload files are mismatches (the signed bytes are the
      target's, not the link's);
    - files inside the signed top-level tree that are absent from the
      manifest are mismatches, so "verified" is a claim about the directory.
    """
    dir_path = Path(dir_path)
    mismatches: list[str] = []
    listed: set[Path] = set()
    for f in manifest["files"]:
        rel = f["path"]
        try:
            p = fsutil.safe_join(dir_path, rel)
        except (ValueError, fsutil.PathEscapeError) as e:
            mismatches.append(f"{rel}: unsafe path ({e})")
            continue
        # safe_join returns the *resolved* path, so p.is_symlink() is always
        # False. Test the name as written, before resolution follows it.
        if (Path(dir_path) / rel).is_symlink():
            mismatches.append(f"{rel}: is a symlink")
            continue
        if not p.is_file():
            mismatches.append(f"{rel}: missing")
            continue
        listed.add(p.resolve())
        if p.stat().st_size != f["size"]:
            mismatches.append(f"{rel}: size mismatch")
            continue
        if sha256_file(p) != f["sha256"]:
            mismatches.append(f"{rel}: sha256 mismatch")

    if not allow_extra:
        # Only the tree(s) the manifest names: a download dir can hold other
        # models, and those are not this manifest's business. Anything inside
        # a named tree that the manifest does not list is a mismatch, so
        # "verified" is a claim about the directory and not just the hashes.
        tops = {Path(f["path"]).parts[0] for f in manifest["files"] if Path(f["path"]).parts}
        for top in sorted(tops):
            try:
                root = fsutil.safe_join(dir_path, top)
            except (ValueError, fsutil.PathEscapeError):
                continue
            if not root.exists():
                continue
            if root.is_symlink():
                mismatches.append(f"{top}: is a symlink")
                continue
            walk = [root] if root.is_file() else sorted(root.rglob("*"))
            for p in walk:
                if p.is_symlink():
                    mismatches.append(f"{p.relative_to(dir_path)}: is a symlink")
                elif p.is_dir():
                    continue
                elif p.resolve() not in listed:
                    mismatches.append(f"{p.relative_to(dir_path)}: not in manifest")
    return mismatches


def _no_dup_keys(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ManifestError(f"duplicate JSON key {key!r} in manifest")
        out[key] = value
    return out


def loads_manifest(text: str) -> dict:
    """Parse manifest JSON, rejecting duplicate keys (RFC 8785 forbids them).

    `catalog` used a plain `json.loads` while `load_manifest` rejected them, so
    the same bytes were two different signed documents depending on which path
    read them — a cross-verifier divergence, not a style issue.
    """
    return json.loads(text, object_pairs_hook=_no_dup_keys)


def load_manifest(path: Path) -> dict:
    return loads_manifest(Path(path).read_text())


def save_manifest(manifest: dict, path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fsutil.atomic_write_json(path, manifest, sort_keys=True)
    return path
