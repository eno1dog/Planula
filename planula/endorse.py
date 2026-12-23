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
  {modelId, revision, manifestDigest, checksDigest, identityDigest} — it cannot
  be replayed onto a different revision, a different manifest with the same
  64-bit revision, or a different check outcome, and it binds the structure and
  vocabulary card the endorser read out of the payload,
- catalog revocation applies: a revoked endorser's vouches stop counting,
- `planula endorse org/model --content <download-dir>` runs the deep
  checks on the local verified copy before signing — you vouch for what
  you actually ran, not for what the manifest claims.
"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime
from pathlib import Path

import rfc8785
from nacl.signing import SigningKey, VerifyKey

from . import catalog as cat
from . import checks as ck
from . import fsutil
from . import identity as ident
from . import manifest as mf
from .keys import key_id, key_id_of

ENDORSEMENTS_DIR = "endorsements"

# Org labels are a free-text field inside the signed body: they are not bound
# to any key and there is no PKI behind them. Say so wherever a tally is shown.
ORG_UNVERIFIED_NOTE = (
    "org labels are self-declared, not bound to any key — count distinct keys, "
    "and treat an org name as a claim, not a verified identity"
)


class EndorsementError(Exception):
    pass


class EndorsementTally(tuple):
    """(count, valid, problems) plus the identity breakdown behind the count.

    It unpacks exactly like the historical 3-tuple, so existing callers keep
    working; ``.keys`` (distinct signing keys), ``.orgs`` (distinct
    self-declared org labels) and ``.notes`` (caveats worth surfacing) are
    extras for a CLI/UI. ``len(tally) == 3`` on purpose.
    """

    def __new__(cls, count, valid, problems, *, keys=(), orgs=(), notes=()):
        tally = super().__new__(cls, (count, valid, problems))
        tally.keys = frozenset(keys)
        tally.orgs = frozenset(orgs)
        tally.notes = list(notes)
        return tally


def _canonical(endorsement: dict) -> bytes:
    return rfc8785.dumps({k: v for k, v in endorsement.items() if k != "signature"})


def build_endorsement(
    manifest: dict,
    report: ck.Report,
    signing_key: SigningKey,
    *,
    org: str = "community",
    note: str = "",
    content_dir: Path | None = None,
) -> dict:
    """Sign a verdict binding (modelId, revision, manifestDigest, checksDigest,
    identityDigest) to a key."""
    try:
        mf.check_shape(manifest)
    except mf.ManifestError as e:
        raise EndorsementError(f"refusing to endorse a malformed manifest: {e}") from e
    if not isinstance(org, str) or not isinstance(note, str):
        raise EndorsementError("org and note must be strings")
    if not report.ok():
        raise EndorsementError(
            "refusing to endorse a failing report — fix the model, not the verdict"
        )
    if not report.content_executed():
        raise EndorsementError(
            "refusing to endorse without the payload: an endorsement says these bytes "
            "hash to the signed manifest, and no digest check ran (run `planula get` "
            "first, or pass --content)"
        )
    digest = manifest.get("manifestDigest")
    try:
        expected_digest = mf.manifest_digest(manifest)
    except Exception as e:  # noqa: BLE001 — a malformed body is not endorsable
        raise EndorsementError(f"manifest digest cannot be computed: {e}") from e
    if not isinstance(digest, str) or digest != expected_digest:
        raise EndorsementError(
            "refusing to endorse a manifest whose manifestDigest is missing or does "
            "not match its signed body"
        )
    if content_dir is None:
        raise EndorsementError(
            "refusing to endorse without the payload: the identity card is read "
            "from the content directory (pass --content DIR)"
        )
    try:
        cards = ident.cards_for_manifest(manifest, content_dir)
        identity_digest = ident.cards_digest(cards)
    except ident.IdentityError as e:
        raise EndorsementError(f"could not read the payload's identity card: {e}") from e
    pub = base64.b64encode(bytes(signing_key.verify_key)).decode()
    body = {
        "schemaVersion": 2,
        "modelId": manifest["modelId"],
        "revision": manifest["revision"],
        "manifestDigest": digest,
        "checksDigest": ck.checks_digest(report),
        "identityDigest": identity_digest,
        "verdict": "verified",
        "org": org,
        "note": note,
        "keyId": key_id(pub),
        "pubkey": pub,
        "signedAt": datetime.now(UTC).isoformat(),
    }
    sig = signing_key.sign(_canonical(body)).signature
    return body | {"signature": base64.b64encode(sig).decode()}


def verify_endorsement(
    endorsement: dict,
    manifest: dict | None = None,
    *,
    revoked: list[dict] | None = None,
    content_dir: Path | None = None,
) -> dict:
    """Validate one endorsement. Returns {'verified': True, 'keyId', 'org'}.
    Raises EndorsementError on any failure (bad signature, wrong model,
    wrong manifest digest, wrong identity card, revoked endorser...)."""
    if not isinstance(endorsement, dict):
        raise EndorsementError("endorsement is not a JSON object")
    if manifest is not None and not isinstance(manifest, dict):
        raise EndorsementError("manifest is not a JSON object")
    if content_dir is not None and manifest is None:
        raise EndorsementError("content_dir needs the manifest to match its signed file list")
    version = endorsement.get("schemaVersion")
    if type(version) is not int or version != 2:
        raise EndorsementError(
            f"unsupported endorsement schemaVersion {version!r} — "
            "endorsements must bind manifestDigest and identityDigest"
        )
    for k in (
        "modelId",
        "revision",
        "manifestDigest",
        "checksDigest",
        "identityDigest",
        "pubkey",
        "signature",
    ):
        if not isinstance(endorsement.get(k), str) or not endorsement[k]:
            raise EndorsementError(f"endorsement missing {k!r}")
    for k in ("manifestDigest", "identityDigest"):
        if not mf.SHA256_RE.match(endorsement[k]):
            raise EndorsementError(f"endorsement {k} is not a lowercase hex sha256")
    try:
        vk = VerifyKey(base64.b64decode(endorsement["pubkey"]))
        vk.verify(_canonical(endorsement), base64.b64decode(endorsement["signature"]))
    except Exception as e:  # noqa: BLE001
        raise EndorsementError(f"endorsement signature invalid: {e}") from e
    expected = key_id(endorsement["pubkey"])
    if endorsement.get("keyId") and endorsement["keyId"] != expected:
        raise EndorsementError(f"keyId mismatch: says {endorsement['keyId']}, hashes to {expected}")
    if manifest is not None:
        if endorsement["modelId"] != manifest.get("modelId") or endorsement[
            "revision"
        ] != manifest.get("revision"):
            raise EndorsementError(
                f"endorsement is for {endorsement['modelId']}@"
                f"{endorsement['revision'][:8]}, not {manifest.get('modelId')}@"
                f"{str(manifest.get('revision'))[:8]}"
            )
        try:
            expected_digest = mf.manifest_digest(manifest)
        except Exception as e:  # noqa: BLE001 — malformed input is a refusal
            raise EndorsementError(f"manifest digest cannot be computed: {e}") from e
        manifest_digest = manifest.get("manifestDigest")
        if not isinstance(manifest_digest, str) or manifest_digest != expected_digest:
            raise EndorsementError(
                "manifest has no valid manifestDigest — cannot check the endorsement's "
                "full-strength binding"
            )
        if endorsement["manifestDigest"] != manifest_digest:
            raise EndorsementError(
                f"endorsement is for manifest {endorsement['manifestDigest'][:12]}, "
                f"not {manifest_digest[:12]}"
            )
        if content_dir is not None:
            try:
                actual_identity = ident.cards_digest(
                    ident.cards_for_manifest(manifest, content_dir)
                )
            except ident.IdentityError as e:
                raise EndorsementError(f"could not read the payload's identity card: {e}") from e
            if endorsement["identityDigest"] != actual_identity:
                raise EndorsementError(
                    "endorsement identity digest does not match the payload's identity card"
                )
    if revoked:
        hit = cat.is_revoked(expected, revoked)
        if hit:
            raise EndorsementError(f"endorser key is REVOKED ({hit.get('reason')})")
    org = endorsement.get("org", "community")
    if org is not None and not isinstance(org, str):
        raise EndorsementError("endorsement org is not a string")
    return {"verified": True, "keyId": expected, "org": org or "community"}


# --- catalog storage -----------------------------------------------------------


def _endorsements_path(catalog_dir: Path, model_id: str) -> Path:
    if not isinstance(model_id, str) or not mf.MODEL_ID_RE.match(model_id):
        raise EndorsementError(f"endorsement modelId is not org/name: {model_id!r}")
    return Path(catalog_dir) / ENDORSEMENTS_DIR / f"{model_id.replace('/', '__')}.json"


def add_endorsement(catalog_dir: Path, endorsement: dict) -> dict:
    """Append an endorsement to the catalog's store for its model.

    A store that exists but cannot be parsed is a hard error: rebuilding from
    ``{}`` would silently discard every other community vouch in the file.
    """
    catalog_dir = cat.init(Path(catalog_dir).expanduser())
    if not isinstance(endorsement, dict):
        raise EndorsementError("endorsement is not a JSON object")
    model_id = endorsement.get("modelId")
    if not isinstance(model_id, str) or not mf.MODEL_ID_RE.match(model_id):
        raise EndorsementError(f"endorsement modelId is not org/name: {model_id!r}")
    key = endorsement.get("keyId")
    if not isinstance(key, str) or not key:
        raise EndorsementError("endorsement has no keyId")
    path = _endorsements_path(catalog_dir, model_id)
    data = {"schemaVersion": 1, "endorsements": []}
    if path.exists():
        try:
            data = fsutil.loads_json(path.read_text())
        except (OSError, ValueError) as e:
            raise EndorsementError(
                f"endorsement store {path} is unreadable or not valid JSON ({e}) — "
                "refusing to overwrite it, because that would drop every existing "
                "vouch; restore it from git/backup or fix it by hand"
            ) from e
        if not isinstance(data, dict) or not isinstance(data.get("endorsements", []), list):
            raise EndorsementError(
                f"endorsement store {path} has an unexpected shape — refusing to "
                "overwrite it; restore it from git/backup or fix it by hand"
            )
    existing = data.setdefault("endorsements", [])
    # one vouch per key per model: replace your old one
    existing = [
        e for e in existing if not isinstance(e, dict) or e.get("keyId") != endorsement["keyId"]
    ]
    existing.append(endorsement)
    existing.sort(key=lambda e: (str(e.get("org", "")), str(e.get("keyId", ""))))
    data["endorsements"] = existing
    fsutil.atomic_write_text(path, json.dumps(data, indent=2) + "\n", mode=0o644)
    return data


def load_endorsements(catalog_source: str, model_id: str) -> list[dict]:
    """All stored endorsements for a model (unverified — filter with
    count_endorsements / verify_endorsement).

    A catalog that publishes no endorsements file (a local miss or a remote
    404) has zero vouches, which can only make a gate stricter. A file that
    exists but does not parse is a refusal instead of an empty list: reading
    it as "nobody endorsed this" would quietly discard community signatures.
    """
    if not isinstance(model_id, str) or not mf.MODEL_ID_RE.match(model_id):
        raise EndorsementError(f"endorsement modelId is not org/name: {model_id!r}")
    rel = f"{ENDORSEMENTS_DIR}/{model_id.replace('/', '__')}.json"
    target = cat._resolve_path(catalog_source, rel)
    if not cat._is_url(target):
        if not Path(target).is_file():
            return []
        try:
            text = cat._read(target)
        except (OSError, ValueError) as e:
            raise EndorsementError(f"cannot read endorsement store {target}: {e}") from e
    else:
        try:
            text = cat._read(target)
        except (OSError, ValueError, cat.CatalogError):
            return []  # nothing published at that URL: zero vouches, never a pass
    try:
        data = fsutil.loads_json(text)
    except ValueError as e:
        raise EndorsementError(
            f"endorsement store {target} is not valid JSON ({e}) — refusing to count "
            "endorsements from a store it cannot parse"
        ) from e
    if not isinstance(data, dict) or not isinstance(data.get("endorsements", []), list):
        raise EndorsementError(f"endorsement store {target} has an unexpected shape")
    return data.get("endorsements", [])


def _signed_at(endorsement: dict) -> str:
    value = endorsement.get("signedAt")
    return value if isinstance(value, str) else ""


def count_endorsements(
    manifest: dict,
    catalog_source: str,
    *,
    revoked: list[dict] | None = None,
    content_dir: Path | None = None,
) -> EndorsementTally:
    """Valid endorsements for this exact manifest revision: signature,
    revision binding, and non-revoked endorser.

    What is *not* re-derived here is which checks the endorser ran: the signed
    ``checksDigest`` names a report this catalog does not have, and two honest
    runs over the same bytes legitimately differ (one had the torrent file, one
    probed the webseeds). The gate that matters is at creation:
    :func:`build_endorsement` refuses a report that never hashed the payload.

    -> (count, valid, problems) where ``count`` is the number of *distinct
    keys* that vouched for this revision; duplicates from the same key are
    collapsed to the newest. The returned tally also carries ``.keys``,
    ``.orgs`` (distinct self-declared labels, reported separately) and
    ``.notes`` so a UI can say the org field is unverified.
    """
    if revoked is None:
        revoked = cat.load_revoked(catalog_source)  # fails closed, never []
    if not isinstance(manifest, dict):
        raise EndorsementError("manifest is not a JSON object")
    publisher_key = key_id_of(manifest)
    best: dict[str, dict] = {}
    problems: list[str] = []
    for e in load_endorsements(catalog_source, manifest.get("modelId")):
        try:
            res = verify_endorsement(e, manifest, revoked=revoked, content_dir=content_dir)
        except EndorsementError as err:
            problems.append(str(err))
            continue
        if e.get("verdict") != "verified":
            problems.append(f"endorsement verdict is {e.get('verdict')!r}")
            continue
        if publisher_key and res["keyId"] == publisher_key:
            problems.append("self-endorsement by the publisher's key — not counted")
            continue
        prev = best.get(res["keyId"])
        if prev is None or _signed_at(e) >= _signed_at(prev):
            best[res["keyId"]] = e
    valid = sorted(best.values(), key=lambda e: (str(e.get("org", "")), str(e.get("keyId", ""))))
    orgs = {e.get("org") or "community" for e in valid}
    notes = [ORG_UNVERIFIED_NOTE] if valid else []
    return EndorsementTally(len(valid), valid, problems, keys=best, orgs=orgs, notes=notes)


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
    on disk), sign the verdict, store it in the catalog.

    The signing key must already exist: `planula keygen` first. Minting a key
    here would make every invocation a new "identity", which is exactly the
    sybil the endorsement count is meant to resist.
    """
    from .keys import load_signing_key

    if isinstance(model_id_or_manifest, dict):
        manifest = model_id_or_manifest
    else:
        manifest, _entry, revoked = cat.resolve_manifest(catalog_source, model_id_or_manifest)
        cat.check_not_revoked(manifest, revoked)
    try:
        mf.check_shape(manifest)
    except mf.ManifestError as e:
        raise EndorsementError(f"refusing to endorse a malformed manifest: {e}") from e
    if signing_key is None:
        try:
            signing_key = load_signing_key()
        except FileNotFoundError as e:
            raise EndorsementError(
                "no publisher key at $PLANULA_HOME/keys/publisher.json — an endorsement "
                "must be signed by a key you control. Run `planula keygen` first, then "
                "re-run `planula endorse`."
            ) from e

    torrent_file = None
    try:
        index = cat.load_index(catalog_source)
        entry = cat.find_entry(index, manifest["modelId"])
        torrent_file = cat.resolve_torrent_file(catalog_source, entry)
    except Exception:  # noqa: BLE001 — torrent is optional for endorsing
        torrent_file = None

    if content_dir is None:
        # Endorsing is a statement about bytes, so find the bytes: a model that
        # was downloaded here is the normal case, and a bare catalog lookup is
        # not enough to sign a verdict about.
        from .keys import DEFAULT_DIR

        guess = DEFAULT_DIR / "downloads" / manifest["modelId"].replace("/", "__")
        if guess.is_dir():
            content_dir = guess
    report = ck.run_checks(
        manifest,
        content_dir=content_dir,
        torrent_file=torrent_file,
        check_webseeds=check_webseeds,
        # an endorsement is a statement about a publisher's release; if the
        # publisher key changed under a pin, the checks must fail rather than
        # let one identity's vouch attach to another identity's bytes.
        tofu=True,
    )
    if not report.ok():
        raise EndorsementError(
            "checks failed — not endorsing. "
            + "; ".join(c.detail for c in report.checks if c.status == ck.FAIL)
        )
    if not report.content_executed():
        raise EndorsementError(
            f"refusing to endorse {manifest['modelId']} without its bytes: run "
            f"`planula get {manifest['modelId']}` first, or pass --content DIR. "
            "An endorsement is a claim that the payload hashes to the signed manifest."
        )
    endorsement = build_endorsement(
        manifest, report, signing_key, org=org, note=note, content_dir=content_dir
    )
    if not cat._is_url(catalog_source):
        add_endorsement(Path(catalog_source), endorsement)
    return endorsement, report
