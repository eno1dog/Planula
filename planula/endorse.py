"""Community endorsements: "I downloaded this and checked it myself."

A signed manifest proves the publisher authored a release. An endorsement
proves a *different* key ran the verification checks on real bytes and
vouches for the result — the community trust layer on top of publisher
trust. Anyone can verify an endorsement's signature; how much a given
endorser's vouch is worth is the user's call (`--min-endorsements` on
`planula get` turns it into a gate).

Design:

- endorsements live in the catalog at endorsements/<org>__<model>.json
  (the catalog is a git repo: contributing endorsements = opening a PR —
  community moderation for free),
- each endorsement is ed25519-signed canonical JSON binding
  {modelId, revision, checksDigest} — it cannot be replayed onto a
  different revision or a different check outcome,
- catalog revocation applies: a revoked endorser's vouches stop counting,
- `planula endorse org/model --content <download-dir>` runs the deep
  checks on the local verified copy before signing — you vouch for what
  you actually ran, not for what the manifest claims.
"""

from __future__ import annotations

import base64
import json
from datetime import datetime, timezone
from pathlib import Path

import rfc8785
from nacl.signing import SigningKey, VerifyKey

from . import checks as ck
from . import catalog as cat
from . import manifest as mf
from .keys import key_id

ENDORSEMENTS_DIR = "endorsements"


class EndorsementError(Exception):
    pass


def _canonical(endorsement: dict) -> bytes:
    return rfc8785.dumps({k: v for k, v in endorsement.items() if k != "signature"})


def build_endorsement(
    manifest: dict,
    report: ck.Report,
    signing_key: SigningKey,
    *,
    org: str = "community",
    note: str = "",
) -> dict:
    """Sign a verdict binding (modelId, revision, checksDigest) to a key."""
    if not report.ok():
        raise EndorsementError(
            "refusing to endorse a failing report — fix the model, not the verdict")
    pub = base64.b64encode(bytes(signing_key.verify_key)).decode()
    body = {
        "schemaVersion": 1,
        "modelId": manifest["modelId"],
        "revision": manifest["revision"],
        "checksDigest": ck.checks_digest(report),
        "verdict": "verified",
        "org": org,
        "note": note,
        "keyId": key_id(pub),
        "pubkey": pub,
        "signedAt": datetime.now(timezone.utc).isoformat(),
    }
    sig = signing_key.sign(_canonical(body)).signature
    return body | {"signature": base64.b64encode(sig).decode()}


def verify_endorsement(
    endorsement: dict,
    manifest: dict | None = None,
    *,
    revoked: list[dict] | None = None,
) -> dict:
    """Validate one endorsement. Returns {'verified': True, 'keyId', 'org'}.
    Raises EndorsementError on any failure (bad signature, wrong model,
    revoked endorser...)."""
    for k in ("modelId", "revision", "checksDigest", "pubkey", "signature"):
        if not endorsement.get(k):
            raise EndorsementError(f"endorsement missing {k!r}")
    try:
        vk = VerifyKey(base64.b64decode(endorsement["pubkey"]))
        vk.verify(_canonical(endorsement), base64.b64decode(endorsement["signature"]))
    except Exception as e:  # noqa: BLE001
        raise EndorsementError(f"endorsement signature invalid: {e}") from e
    expected = key_id(endorsement["pubkey"])
    if endorsement.get("keyId") and endorsement["keyId"] != expected:
        raise EndorsementError(
            f"keyId mismatch: says {endorsement['keyId']}, hashes to {expected}")
    if manifest is not None:
        if endorsement["modelId"] != manifest.get("modelId") or \
                endorsement["revision"] != manifest.get("revision"):
            raise EndorsementError(
                f"endorsement is for {endorsement['modelId']}@"
                f"{endorsement['revision'][:8]}, not {manifest.get('modelId')}@"
                f"{str(manifest.get('revision'))[:8]}")
    if revoked:
        hit = cat.is_revoked(expected, revoked)
        if hit:
            raise EndorsementError(f"endorser key is REVOKED ({hit.get('reason')})")
    return {"verified": True, "keyId": expected,
            "org": endorsement.get("org", "community")}


# --- catalog storage -----------------------------------------------------------


def _endorsements_path(catalog_dir: Path, model_id: str) -> Path:
    return Path(catalog_dir) / ENDORSEMENTS_DIR / \
        f"{model_id.replace('/', '__')}.json"


def add_endorsement(catalog_dir: Path, endorsement: dict) -> dict:
    """Append an endorsement to the catalog's store for its model."""
    catalog_dir = cat.init(Path(catalog_dir).expanduser())
    path = _endorsements_path(catalog_dir, endorsement["modelId"])
    data = {"schemaVersion": 1, "endorsements": []}
    if path.exists():
        try:
            data = json.loads(path.read_text())
        except ValueError:
            pass  # corrupt store: rebuild rather than refuse
    existing = data.setdefault("endorsements", [])
    # one vouch per key per model: replace your old one
    existing = [e for e in existing if e.get("keyId") != endorsement["keyId"]]
    existing.append(endorsement)
    existing.sort(key=lambda e: (e.get("org", ""), e.get("keyId", "")))
    data["endorsements"] = existing
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")
    return data


def load_endorsements(catalog_source: str, model_id: str) -> list[dict]:
    """All stored endorsements for a model (unverified — filter with
    count_endorsements / verify_endorsement)."""
    rel = f"{ENDORSEMENTS_DIR}/{model_id.replace('/', '__')}.json"
    try:
        text = cat._read(cat._resolve_path(catalog_source, rel))
        return json.loads(text).get("endorsements", [])
    except (cat.CatalogError, OSError, ValueError):
        return []


def count_endorsements(
    manifest: dict,
    catalog_source: str,
    *,
    revoked: list[dict] | None = None,
) -> tuple[int, list[dict], list[str]]:
    """Valid endorsements for this exact manifest revision: signature,
    revision binding, and non-revoked endorser. -> (count, valid, problems)."""
    if revoked is None:
        try:
            revoked = cat.load_revoked(catalog_source)
        except Exception:  # noqa: BLE001
            revoked = []
    valid, problems = [], []
    seen_keys = set()
    for e in load_endorsements(catalog_source, manifest["modelId"]):
        try:
            res = verify_endorsement(e, manifest, revoked=revoked)
        except EndorsementError as err:
            problems.append(str(err))
            continue
        if e.get("verdict") != "verified":
            problems.append(f"endorsement verdict is {e.get('verdict')!r}")
            continue
        if res["keyId"] in seen_keys:
            continue  # dedupe paranoia
        if res["keyId"] == (manifest.get("publisher") or {}).get("keyId"):
            problems.append("self-endorsement by the publisher — not counted")
            continue
        seen_keys.add(res["keyId"])
        valid.append(e)
    return len(valid), valid, problems


def endorse(
    model_id_or_manifest: str | dict,
    catalog_source: str,
    *,
    content_dir: Path | None = None,
    signing_key: SigningKey | None = None,
    org: str = "community",
    note: str = "",
    check_webseeds: bool = True,
) -> tuple[dict, ck.Report]:
    """The endorser flow: resolve the model, run checks (deep if content is
    on disk), sign the verdict, store it in the catalog."""
    from .keys import load_signing_key
    if isinstance(model_id_or_manifest, dict):
        manifest = model_id_or_manifest
    else:
        manifest, _entry, revoked = cat.resolve_manifest(catalog_source, model_id_or_manifest)
        cat.check_not_revoked(manifest, revoked)
    if signing_key is None:
        from .keys import keygen
        try:
            signing_key = load_signing_key()
        except FileNotFoundError:
            # a community verifier is a fresh identity: keygen on first vouch
            keygen()
            signing_key = load_signing_key()

    torrent_file = None
    try:
        index = cat.load_index(catalog_source)
        entry = cat.find_entry(index, manifest["modelId"])
        torrent_file = cat.resolve_torrent_file(catalog_source, entry)
    except Exception:  # noqa: BLE001 — torrent is optional for endorsing
        torrent_file = None

    report = ck.run_checks(
        manifest, content_dir=content_dir, torrent_file=torrent_file,
        check_webseeds=check_webseeds,
    )
    if not report.ok():
        raise EndorsementError(
            "checks failed — not endorsing. "
            + "; ".join(c.detail for c in report.checks if c.status == ck.FAIL))
    endorsement = build_endorsement(manifest, report, signing_key, org=org, note=note)
    if not cat._is_url(catalog_source):
        add_endorsement(Path(catalog_source), endorsement)
    return endorsement, report
