"""Signed manifests: the trust root for Planula releases.

A manifest binds a model release (file set + hashes) to a publisher's
ed25519 key and to the BitTorrent swarm (magnet). Two payloads are signed
for defense in depth (reference: docs/reference/02-trust-and-manifests.md §7):

1. The JCS-canonical (RFC 8785) JSON manifest with signature fields removed.
2. A sha256sum-style text manifest ("<sha256>  <path>" per line, sorted by
   path) — verifiable with plain `sha256sum -c` tooling.

`revision` = sha256(sums text)[0:16]; it doubles as the HF-cache snapshot id,
so identical weights land in the same cache slot on every machine.
"""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import rfc8785
from nacl.exceptions import BadSignatureError
from nacl.signing import SigningKey, VerifyKey

from .keys import KeyMismatchError, key_id, verify_or_pin  # noqa: F401 (re-export)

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
                "path": str(rel),
                "size": p.stat().st_size,
                "sha256": sha256_file(p),
                "format": fmt,
                "execRisk": risk,
            }
        )
    return entries


def sums_text(files: list[dict]) -> str:
    """The sha256sum-style signed payload: '<sha256>  <path>' sorted by path."""
    lines = sorted(f"{f['sha256']}  {f['path']}" for f in files)
    return "\n".join(lines) + "\n"


def revision_for(files: list[dict]) -> str:
    return hashlib.sha256(sums_text(files).encode()).hexdigest()[:16]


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
    org: str = "local",
    publisher_pubkey_b64: str | None = None,
) -> dict:
    if "/" not in model_id:
        raise ManifestError(f"model id must look like org/name, got {model_id!r}")
    if license_spdx not in SPDX_ALLOWLIST:
        if license_spdx in RESTRICTED_LICENSES:
            raise ManifestError(
                f"{license_spdx} is redistributable only with conditions; "
                "pass --allow-restricted and ensure LICENSE/NOTICE files are "
                "included in the payload."
            )
        raise ManifestError(f"license {license_spdx!r} is not on the allowlist")
    return {
        "schemaVersion": 1,
        "modelId": model_id,
        "revision": revision_for(files),
        "description": description,
        "baseModel": base_model,
        "license": {"spdx": license_spdx, "redistributable": True},
        "files": files,
        "magnet": magnet,
        "torrentUrl": torrent_url,
        "webseeds": webseeds or [],
        "publisher": {
            "org": org,
            "keyId": key_id(publisher_pubkey_b64) if publisher_pubkey_b64 else None,
            "pubkey": publisher_pubkey_b64,
        },
        "createdAt": datetime.now(UTC).isoformat(),
    }


# --- signing & verification -------------------------------------------------


def _canonical_bytes(manifest: dict) -> bytes:
    payload = {k: v for k, v in manifest.items() if k != "signatures"}
    return rfc8785.dumps(payload)


def sign_manifest(manifest: dict, signing_key: SigningKey) -> dict:
    """Sign the canonical JSON and the sums text; fills manifest['signatures']."""
    canonical = _canonical_bytes(manifest)
    sums = sums_text(manifest["files"]).encode()
    manifest["signatures"] = {
        "manifest": base64.b64encode(signing_key.sign(canonical).signature).decode(),
        "sums": base64.b64encode(signing_key.sign(sums).signature).decode(),
    }
    return manifest


def verify_manifest(
    manifest: dict,
    *,
    tofu: bool = True,
    accept_new_key: bool = False,
    tofu_store=None,
) -> dict:
    """Verify both signatures; optionally run the TOFU pin check.

    Returns {"verified": True, "publisher": org, "keyId": ...}.
    Raises VerificationError / KeyMismatchError on any failure.
    """
    if "signatures" not in manifest:
        raise VerificationError("manifest is unsigned")
    publisher = manifest.get("publisher") or {}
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

    if tofu:
        verify_or_pin(
            publisher.get("org", "unknown"),
            pubkey_b64,
            accept_new_key=accept_new_key,
            **({} if tofu_store is None else {"store": tofu_store}),
        )

    # keyId consistency
    expected = key_id(pubkey_b64)
    if publisher.get("keyId") and publisher["keyId"] != expected:
        raise VerificationError(
            f"keyId mismatch: manifest says {publisher['keyId']}, pubkey hashes to {expected}"
        )
    return {"verified": True, "publisher": publisher.get("org"), "keyId": expected}


def verify_directory(dir_path: Path, manifest: dict) -> list[str]:
    """Re-hash every manifest file under dir (paths are relative to the
    torrent name, which is the top-level dir). Returns list of mismatches."""
    dir_path = Path(dir_path)
    mismatches = []
    for f in manifest["files"]:
        p = dir_path / f["path"]
        if not p.is_file():
            mismatches.append(f"{f['path']}: missing")
            continue
        if p.stat().st_size != f["size"]:
            mismatches.append(f"{f['path']}: size mismatch")
            continue
        if sha256_file(p) != f["sha256"]:
            mismatches.append(f"{f['path']}: sha256 mismatch")
    return mismatches


def load_manifest(path: Path) -> dict:
    return json.loads(Path(path).read_text())


def save_manifest(manifest: dict, path: Path) -> Path:
    path = Path(path)
    path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    return path
