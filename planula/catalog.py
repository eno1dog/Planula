"""The catalog: turn `planula get org/model` into a real thing.

M1 design (git+PR catalog): a catalog is just a directory (or an HTTP host
serving one) with three artifacts — every PR is CI-checkable with
`planula catalog verify`, and clients verify the individually-signed
manifests anyway, so the catalog is *discovery*, never *trust*:

    index.json                       # list of models -> where their manifest is
    manifests/<org>__<model>.json    # the signed manifests (trust root)
    revoked.json                     # publisher keys that must not be trusted

Revocation is checked at get/verify time against the catalog's revoked.json.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from . import fsutil, netguard
from . import manifest as mf
from .keys import (
    current_home,
    key_id,  # noqa: F401 (re-export convenience)
    key_id_of,
)

INDEX_NAME = "index.json"
REVOKED_NAME = "revoked.json"
MAX_INDEX_BYTES = netguard.MAX_INDEX_BYTES
MAX_MANIFEST_BYTES = netguard.MAX_MANIFEST_BYTES


class CatalogError(Exception):
    pass


class RevokedKeyError(CatalogError):
    pass


# --- loading -----------------------------------------------------------------


def _is_url(source: str) -> bool:
    return source.startswith(("http://", "https://"))


def _read(source: str, *, max_bytes: int = MAX_MANIFEST_BYTES) -> str:
    if _is_url(source):
        # The implicit private opt-in is an address literal the user typed
        # (10.0.0.5, localhost); a catalog hostname that merely resolves
        # privately is refused. That is safe here because every URL derived
        # from a catalog goes through `_resolve_path`, which pins it to the
        # same origin the user named. Do not pass allow_private=True to make a
        # LAN hostname work: use the address. A name is refused by design.
        body = netguard.fetch(source, timeout=15, max_bytes=max_bytes).body
        return body.decode("utf-8")
    p = Path(source).expanduser()
    if not p.is_file():
        raise CatalogError(f"no such file: {p}")
    if p.stat().st_size > max_bytes:
        raise CatalogError(f"refusing to read {p}: larger than {max_bytes} bytes")
    return p.read_text()


def _resolve_path(catalog_source: str, rel: str) -> str:
    """Resolve a catalog-relative manifest path against a dir or a URL root.

    Catalog entries are untrusted input. For a local catalog the result must
    stay inside the catalog directory (no absolute paths, no ``..``, no NUL);
    for a remote catalog the result must stay inside the catalog URL.
    """
    if _is_url(catalog_source):
        root = catalog_source
        if root.endswith(INDEX_NAME):
            root = root[: -len(INDEX_NAME)]
        if not root.endswith("/"):
            root += "/"
        target = urljoin(root, rel)
        base = urlsplit(root)
        got = urlsplit(target)
        if got.scheme not in ("http", "https") or got.netloc != base.netloc:
            raise CatalogError(f"catalog path escapes its origin: {rel!r}")
        if not got.path.startswith(base.path):
            raise CatalogError(f"catalog path escapes its root: {rel!r}")
        return target
    if _is_url(rel):
        raise CatalogError(f"local catalog entry points at a URL: {rel!r}")
    try:
        return str(fsutil.safe_join(Path(catalog_source).expanduser(), rel))
    except ValueError as e:
        raise CatalogError(f"unsafe catalog path {rel!r}: {e}") from e


def load_index(catalog_source: str) -> dict:
    if _is_url(catalog_source):
        text = _read(
            catalog_source
            if catalog_source.endswith(INDEX_NAME)
            else catalog_source.rstrip("/") + "/" + INDEX_NAME
        )
    else:
        p = Path(catalog_source).expanduser()
        path = p if p.name == INDEX_NAME else p / INDEX_NAME
        text = _read(str(path))
    try:
        index = fsutil.loads_json(text)
    except ValueError as e:
        raise CatalogError(f"catalog index is not valid JSON: {e}") from e
    if not isinstance(index, dict):
        raise CatalogError("catalog index is not a JSON object")
    if index.get("schemaVersion") != 1:
        raise CatalogError(f"unsupported catalog schemaVersion: {index.get('schemaVersion')!r}")
    models = index.get("models", [])
    if not isinstance(models, list) or any(not isinstance(e, dict) for e in models):
        raise CatalogError("catalog index 'models' is not a list of entries")
    return index


def _parse_revoked(text: str, *, source: str) -> list[dict]:
    """-> revocation entries, each an object with a string ``keyId``.

    Both published shapes are accepted: ``{"schemaVersion": 1, "revoked": [...]}``
    and a bare list. Entries may be key-id strings or objects. Anything else is
    a refusal — a half-understood revocation list is not a safe input.
    """
    try:
        data = fsutil.loads_json(text)
    except ValueError as e:
        raise CatalogError(
            f"revocation list {source} is not valid JSON ({e}) — refusing to continue "
            "without a revocation list"
        ) from e
    if isinstance(data, dict):
        revoked = data.get("revoked", [])
    elif isinstance(data, list):
        revoked = data
    else:
        raise CatalogError(
            f"revocation list {source} is neither an object nor a list — refusing to "
            "continue without a revocation list"
        )
    if not isinstance(revoked, list):
        raise CatalogError(f"revocation list {source} has a non-list 'revoked' field")
    entries: list[dict] = []
    for r in revoked:
        if isinstance(r, str):
            entries.append({"keyId": r})
        elif isinstance(r, dict) and isinstance(r.get("keyId"), str):
            entries.append(r)
        else:
            raise CatalogError(
                f"revocation list {source} has an entry that is neither a key id nor an "
                "object with a string keyId"
            )
    return entries


REVOCATION_MEMORY = "revocations.json"


def _source_key(catalog_source: str) -> str:
    """One identity per catalog, for the local memory of its revocation list."""
    if _is_url(catalog_source):
        base = (
            catalog_source
            if catalog_source.endswith(INDEX_NAME)
            else catalog_source.rstrip("/") + "/"
        )
        return base.rstrip("/")
    p = Path(catalog_source).expanduser()
    if p.name in (INDEX_NAME, REVOKED_NAME):
        p = p.parent
    return str(p.resolve())


def _remember_revocations(source_key: str, entries: list[dict]) -> list[dict]:
    """Union what the catalog says now with every revocation already seen.

    The revocation list is served by the same host it defends against, so a
    catalog that changes hands can answer `{"revoked": []}` and a client would
    treat a revoked key as valid again. Once a revocation has been seen it is
    kept here, and a later list can add to it but never take anything away.

    This is not a signature and it does not authenticate first contact — a
    catalog you have never met can still hide a revocation. It closes the
    downgrade, which was possible silently on every request.
    """
    path = current_home() / REVOCATION_MEMORY
    try:
        data = fsutil.loads_json(path.read_text())
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    catalogs = data.get("catalogs")
    if not isinstance(catalogs, dict):
        catalogs = {}
    known = catalogs.get(source_key)
    if not isinstance(known, list):
        known = []

    merged: list[dict] = []
    seen: set[str] = set()
    for entry in known + entries:
        if not isinstance(entry, dict):
            continue
        kid = entry.get("keyId")
        if not isinstance(kid, str) or not kid or kid in seen:
            continue
        seen.add(kid)
        merged.append(entry)

    if merged != known:
        catalogs[source_key] = merged
        data["catalogs"] = catalogs
        try:
            fsutil.atomic_write_json(path, data, mode=0o644)
        except (OSError, ValueError):
            pass  # an unwritable state dir must not fail a download
    return merged


def load_revoked(catalog_source: str) -> list[dict]:
    """The catalog's revocation list.

    Absence means "nothing revoked" *only* when a local catalog has no
    revoked.json at all. A remote catalog that errors, or any catalog whose
    list cannot be read or parsed, is a refusal: returning ``[]`` there would
    let the very host revocation defends against switch revocation off.
    """
    if _is_url(catalog_source):
        base = (
            catalog_source
            if catalog_source.endswith(INDEX_NAME)
            else catalog_source.rstrip("/") + "/"
        )
        url = urljoin(base, REVOKED_NAME)
        try:
            text = _read(url)
        except (CatalogError, OSError, ValueError) as e:
            raise CatalogError(
                f"cannot read the catalog's revocation list at {url}: {e} — refusing to "
                "continue without it"
            ) from e
        return _remember_revocations(_source_key(catalog_source), _parse_revoked(text, source=url))
    p = Path(catalog_source).expanduser()
    if p.name == INDEX_NAME:
        path = p.parent / REVOKED_NAME  # local source named the index file
    elif p.name == REVOKED_NAME:
        path = p
    else:
        path = p / REVOKED_NAME
    source_key = _source_key(catalog_source)
    if not path.exists():
        # No list here, but a revocation seen on an earlier run still stands.
        return _remember_revocations(source_key, [])
    try:
        text = _read(str(path))
    except (CatalogError, OSError, ValueError) as e:
        raise CatalogError(f"cannot read the revocation list {path}: {e}") from e
    return _remember_revocations(source_key, _parse_revoked(text, source=str(path)))


def is_revoked(key_id_value: str, revoked: list[dict]) -> dict | None:
    for r in revoked:
        if isinstance(r, str):
            if r == key_id_value:
                return {"keyId": r}
            continue
        if isinstance(r, dict) and r.get("keyId") == key_id_value:
            return r
    return None


# --- resolution ----------------------------------------------------------------


def resolve_torrent_file(
    catalog_source: str, entry: dict, cache_dir: Path | None = None
) -> str | None:
    """Local path to the catalog's copy of the .torrent (downloading it if
    the catalog is remote). None if the entry has no torrentPath."""
    rel = entry.get("torrentPath")
    if not rel:
        return None
    if not isinstance(rel, str):
        raise CatalogError("catalog entry has a non-string torrentPath")
    resolved = _resolve_path(catalog_source, rel)
    if not _is_url(resolved):
        return resolved if Path(resolved).is_file() else None
    from .keys import DEFAULT_DIR

    cache = Path(cache_dir) if cache_dir else DEFAULT_DIR / "torrents"
    cache.mkdir(parents=True, exist_ok=True)
    name = rel.rsplit("/", 1)[-1]
    if not name or name in (".", ".."):
        raise CatalogError(f"catalog torrentPath has no usable filename: {rel!r}")
    # Keyed by revision, not by basename: `torrents/model.torrent` is a normal
    # name in two catalogs, and a bare basename made the second model reuse the
    # first model's torrent (then fail its binding check, confusingly). A new
    # revision is a new torrent, so it must not reuse the cached old one.
    rev = entry.get("revision")
    key = f"{rev}-{name}" if isinstance(rev, str) and rev else name
    try:
        dest = fsutil.safe_join(cache, key)
    except ValueError as e:
        raise CatalogError(f"unsafe torrent filename {key!r}: {e}") from e
    if not dest.is_file():
        body = netguard.fetch(resolved, timeout=30, max_bytes=32 << 20).body
        fsutil.atomic_write_bytes(dest, body)
    return str(dest)


def verify_torrent_matches(torrent_file: str, manifest: dict) -> None:
    """Cross-check a `.torrent` against the signed magnet (v1 btih, v2 btmh,
    and the file list). A tampered catalog could swap the torrent file; this
    fails fast instead of after a full download.

    Deliberately the *same* comparison `planula get` and `planula verify` use,
    so there is one definition of "this torrent is the signed one". A magnet
    with no recognisable hash is a failure here, not a pass: the point of the
    check is the manifest binding, and "nothing to compare" is not a match.
    """
    from . import checks as ck

    status, detail = ck.check_torrent_matches(torrent_file, manifest)
    if status == ck.FAIL:
        raise CatalogError(detail)


def find_entry(index: dict, model_id: str) -> dict:
    for e in index.get("models", []):
        if e.get("modelId") == model_id:
            return e
    raise CatalogError(
        f"model {model_id!r} not in catalog ({len(index.get('models', []))} models indexed)"
    )


def bind_entry(entry: dict, manifest: dict, model_id: str) -> None:
    """The index names a model; the manifest says which model it is.

    A hostile catalog can serve any publisher's real, correctly signed manifest
    under the name you asked for. Every signature check passes, because the
    signature is genuine — it belongs to a different model. Nothing downstream
    compares the requested name to the signed one, so it happens here, for
    `get` and `catalog verify` alike.
    """
    signed_id = manifest.get("modelId")
    if signed_id != model_id:
        raise CatalogError(
            f"the catalog's entry for {model_id!r} points at a manifest for "
            f"{signed_id!r}. Refusing: a signature proves who signed these bytes, "
            "not that they are the model you asked for."
        )
    revision = entry.get("revision")
    if revision and revision != manifest.get("revision"):
        raise CatalogError(
            f"{model_id!r}: the index says revision {revision}, the manifest says "
            f"{manifest.get('revision')} — the entry and the signed file disagree"
        )
    kid = key_id_of(manifest)
    entry_kid = entry.get("keyId")
    if entry_kid and kid and entry_kid != kid:
        raise CatalogError(
            f"{model_id!r}: the index names publisher key {entry_kid}, the manifest "
            f"is signed by {kid} — the entry and the signed file disagree"
        )


def resolve_manifest(catalog_source: str, model_id: str) -> tuple[dict, dict, list[dict]]:
    """-> (manifest, index entry, revoked list). Caller must still verify."""
    index = load_index(catalog_source)
    entry = find_entry(index, model_id)
    revoked = load_revoked(catalog_source)
    manifest_path = entry.get("manifestPath") or entry.get("manifestUrl")
    if not manifest_path:
        raise CatalogError(f"catalog entry for {model_id} has no manifestPath")
    if not isinstance(manifest_path, str):
        raise CatalogError(f"catalog entry for {model_id} has a non-string manifestPath")
    try:
        manifest = mf.loads_manifest(_read(_resolve_path(catalog_source, manifest_path)))
    except (ValueError, mf.ManifestError) as e:
        raise CatalogError(
            f"catalog manifest {manifest_path!r} for {model_id} is not valid JSON: {e}"
        ) from e
    try:
        mf.check_shape(manifest)
    except mf.ManifestError as e:
        raise CatalogError(f"catalog manifest {manifest_path!r} is malformed: {e}") from e
    bind_entry(entry, manifest, model_id)
    return manifest, entry, revoked


# A revoked key is revoked; a replacement key is not a fix. Say so wherever a
# publisher (or a publisher-facing command) is about to be refused.
ROTATION_NOTE = (
    "note: a new key from the same org is a rotation, not a remediation — "
    "revocation follows the key, so the replacement needs a fresh endorsement "
    "round from the community"
)


def check_not_revoked(manifest: dict, revoked: list[dict], *, hint: str | None = None) -> None:
    """Refuse a manifest whose *actual* pubkey is revoked.

    The key id is recomputed from the signed pubkey rather than read from
    ``publisher.keyId``: that field is optional, so a revoked publisher could
    otherwise re-sign with it omitted and sail through every check.
    """
    kid = key_id_of(manifest)
    if not kid:
        return
    hit = is_revoked(kid, revoked)
    if hit:
        message = (
            f"publisher key {kid} is REVOKED ({hit.get('reason', 'no reason given')}) — "
            "refusing to use this manifest"
        )
        raise RevokedKeyError(f"{message}. {hint}" if hint else message)


# --- building a catalog ----------------------------------------------------------


def init(catalog_dir: Path) -> Path:
    catalog_dir = Path(catalog_dir).expanduser()
    if catalog_dir.exists() and not catalog_dir.is_dir():
        raise CatalogError(f"catalog path is not a directory: {catalog_dir}")
    (catalog_dir / "manifests").mkdir(parents=True, exist_ok=True)
    index_path = catalog_dir / INDEX_NAME
    if not index_path.exists():
        fsutil.atomic_write_json(index_path, {"schemaVersion": 1, "models": []})
    revoked_path = catalog_dir / REVOKED_NAME
    if not revoked_path.exists():
        fsutil.atomic_write_json(revoked_path, {"schemaVersion": 1, "revoked": []})
    return catalog_dir


def _refuse_a_failing_report(raw: bytes, safe_name: str, manifest: dict) -> None:
    """An index entry is a recommendation. Do not add one whose own report FAILed.

    The report is unsigned and a publisher can omit it, so this is not the
    trust boundary — `catalog verify` is. But `catalog add` is where index.json
    is produced, and indexing a pack that says `exec-risk: FAIL` in the file
    shipped beside the manifest made the failure a dead letter.
    """
    try:
        report = fsutil.loads_json(raw)
    except ValueError:
        return
    if not isinstance(report, dict):
        return
    summary = report.get("summary")
    failed = [
        c.get("id") or c.get("title") or "?"
        for c in report.get("checks") or []
        if isinstance(c, dict) and c.get("status") == "fail"
    ]
    # Count the statuses, do not only read `summary`: the file is input, and a
    # hand-edited summary that disagrees with its own checks must not turn a
    # FAIL into an indexable pack.
    if failed or (isinstance(summary, dict) and summary.get("fail", 0)):
        raise CatalogError(
            f"refusing to index {safe_name}: its pack-time report has failures "
            f"({', '.join(str(f) for f in failed) or 'see verification.json'}). "
            "Fix the payload and re-pack."
        )
    # A report about other bytes says nothing about these, and must not be
    # published as if it did.
    if report.get("revision") not in (None, manifest.get("revision")):
        raise CatalogError(
            f"refusing to index {safe_name}: verification.json describes revision "
            f"{report.get('revision')!r}, not {manifest.get('revision')!r}"
        )


def add(catalog_dir: Path, packed_dir: Path, *, replace: bool = False) -> dict:
    """Add a `planula pack` output dir to a local catalog. Returns the entry.

    The manifest must actually verify (signed, internally consistent) — an
    index of unverifiable entries is worse than no index, because clients
    discover it before they discover the problem.
    """
    catalog_dir = init(Path(catalog_dir).expanduser())
    packed_dir = Path(packed_dir).expanduser()
    manifest_file = packed_dir / "manifest.json"
    if not manifest_file.is_file():
        raise CatalogError(
            f"{manifest_file} not found — pass the .planula directory `planula pack` wrote"
        )
    m = mf.load_manifest(manifest_file)
    try:
        mf.verify_manifest(m, tofu=False)
    except Exception as e:  # noqa: BLE001
        raise CatalogError(f"refusing to index an unverifiable manifest: {e}") from e
    # A revoked publisher must not be re-indexed. Re-indexing a fresh key from
    # the same org would launder the revocation, so the message says why that
    # is not a fix.
    try:
        check_not_revoked(m, load_revoked(str(catalog_dir)), hint=ROTATION_NOTE)
    except RevokedKeyError as e:
        raise CatalogError(f"refusing to index a revoked publisher: {e}") from e
    safe_name = m["modelId"].replace("/", "__")
    entry = {
        "modelId": m["modelId"],
        "revision": m["revision"],
        "license": m["license"]["spdx"],
        "totalSize": sum(f["size"] for f in m["files"]),
        "magnet": m.get("magnet"),
        "webseeds": m.get("webseeds") or [],
        "manifestPath": f"manifests/{safe_name}.json",
        "torrentPath": f"torrents/{safe_name}.torrent",
        "publisher": (m.get("publisher") or {}).get("org"),
        "keyId": key_id_of(m),
        "addedAt": datetime.now(UTC).isoformat(),
    }
    dest = catalog_dir / entry["manifestPath"]
    if dest.is_file():
        try:
            old_manifest = fsutil.loads_json(dest.read_text())
        except ValueError:
            old_manifest = None
        old_revision = old_manifest.get("revision") if isinstance(old_manifest, dict) else None
        if old_revision and old_revision != m["revision"] and not replace:
            raise CatalogError(
                f"{dest.name} already holds revision {old_revision}. Republish with "
                "`catalog add --replace` if this is a deliberate update; clients keep "
                "the old revision pinned until they see the new manifest."
            )
        if isinstance(old_manifest, dict):
            old_pub = old_manifest.get("publisher")
            old_key = old_pub.get("pubkey") if isinstance(old_pub, dict) else None
            new_key = (m.get("publisher") or {}).get("pubkey")
            old_version = old_manifest.get("version")
            new_version = m.get("version")
            if old_key == new_key and type(old_version) is int:
                if type(new_version) is not int:
                    raise CatalogError(
                        f"{m['modelId']} is already at version {old_version}; refusing "
                        "to replace it with a manifest that has no version/expires — "
                        "repack a new release with version and expiry instead"
                    )
                if new_version < old_version:
                    raise CatalogError(
                        f"{m['modelId']} is already at version {old_version}; refusing "
                        f"to replace it with older version {new_version} — bump --version "
                        "for every release"
                    )
                if new_version == old_version and old_manifest.get("manifestDigest") != m.get(
                    "manifestDigest"
                ):
                    raise CatalogError(
                        f"{m['modelId']} version {new_version} already exists with a "
                        "different manifestDigest — bump --version rather than reusing a "
                        "release number for different signed bytes"
                    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    fsutil.atomic_write_bytes(dest, manifest_file.read_bytes())
    # the pack-time verification report rides along (deep checks ran on the
    # real bytes when the publisher packed; this gate re-runs what it can)
    if (packed_dir / "verification.json").is_file():
        raw = (packed_dir / "verification.json").read_bytes()
        _refuse_a_failing_report(raw, safe_name, m)
        entry["verificationPath"] = f"verifications/{safe_name}.json"
        vdest = catalog_dir / entry["verificationPath"]
        vdest.parent.mkdir(parents=True, exist_ok=True)
        fsutil.atomic_write_bytes(vdest, raw)
    # the .torrent rides along: magnet metadata can only come from peers/DHT,
    # never from a webseed (BEP 19 serves pieces), so the catalog also serves
    # the metainfo for zero-peer webseed-only swarms
    torrents = sorted(Path(packed_dir).glob("*.torrent"))
    if torrents:
        # Prefer the torrent named after the model, so a stale file left in the
        # pack dir can never be indexed by accident.
        short = m["modelId"].rsplit("/", 1)[-1]
        pick = next((t for t in torrents if t.stem == short), torrents[0])
        # Index nothing the signed magnet does not describe: a torrent that
        # names different bytes would hand clients a payload the publisher
        # never signed, and the catalog is the thing they trust to be right.
        from . import checks as ck

        status, detail = ck.check_torrent_matches(str(pick), m)
        if status == ck.FAIL:
            raise CatalogError(
                f"refusing to index a torrent that does not match the signed manifest: {detail}"
            )
        tdest = catalog_dir / entry["torrentPath"]
        tdest.parent.mkdir(parents=True, exist_ok=True)
        fsutil.atomic_write_bytes(tdest, pick.read_bytes())
    else:
        entry["torrentPath"] = None
    index = load_index(str(catalog_dir))
    models = [e for e in index["models"] if e.get("modelId") != m["modelId"]]
    models.append(entry)
    models.sort(key=lambda e: str(e.get("modelId") or ""))
    index["models"] = models
    fsutil.atomic_write_json(catalog_dir / INDEX_NAME, index)
    return entry


def revoke(catalog_dir: Path, key_id_value: str, reason: str) -> dict:
    catalog_dir = init(Path(catalog_dir).expanduser())
    if not isinstance(key_id_value, str) or not key_id_value.strip():
        raise CatalogError("a revoked key id must be a non-empty string")
    path = catalog_dir / REVOKED_NAME
    try:
        revoked = _parse_revoked(path.read_text(), source=str(path))
    except OSError as e:
        raise CatalogError(f"cannot read the revocation list {path}: {e}") from e
    if any(r.get("keyId") == key_id_value for r in revoked):
        raise CatalogError(f"{key_id_value} is already revoked")
    entry = {
        "keyId": key_id_value,
        "reason": reason,
        "revokedAt": datetime.now(UTC).isoformat(),
    }
    revoked.append(entry)
    fsutil.atomic_write_json(path, {"schemaVersion": 1, "revoked": revoked})
    return entry


# --- verification (the CI gate) ----------------------------------------------------


def verify(
    catalog_source: str,
    *,
    check_webseeds: bool = True,
    check_upstream: bool = True,
    allow_private_webseeds: bool = False,
) -> list[dict]:
    """Verify every catalog entry with the full checks suite (signature,
    license, payload safety, webseed floor, torrent btih, endorsements).
    Returns a report list; failures have ok=False + error. Raises nothing —
    the caller decides (CI: any not-ok -> exit 1)."""
    from . import checks as ck
    from . import endorse as en

    index = load_index(catalog_source)
    revoked = load_revoked(catalog_source)
    report = []
    for entry in index.get("models", []):
        model_id = entry.get("modelId", "?")
        try:
            manifest_path = entry.get("manifestPath") or entry.get("manifestUrl")
            if not manifest_path:
                raise CatalogError("entry has no manifestPath")
            if not isinstance(manifest_path, str):
                raise CatalogError("entry has a non-string manifestPath")
            try:
                m = mf.loads_manifest(_read(_resolve_path(catalog_source, manifest_path)))
            except (ValueError, mf.ManifestError) as e:
                raise CatalogError(f"manifest {manifest_path!r} is not valid JSON: {e}") from e
            # Everything below reads m's fields; reject a wrong shape here so a
            # hostile manifest is a refusal instead of a TypeError mid-check.
            try:
                mf.check_shape(m)
            except mf.ManifestError as e:
                raise CatalogError(
                    f"checks failed: manifest {manifest_path!r} is malformed: {e}"
                ) from e
            # consistency with the index, the same rule `get` applies
            bind_entry(entry, m, model_id)
            check_not_revoked(m, revoked, hint=ROTATION_NOTE)

            # the checks suite (signature, license, payload paths, exec-risk,
            # webseed floor with size match, torrent btih)
            torrent_file = resolve_torrent_file(catalog_source, entry)
            r = ck.run_checks(
                m,
                torrent_file=torrent_file,
                check_webseeds=check_webseeds,
                check_upstream=check_upstream,
                tofu=False,
                allow_private_webseeds=allow_private_webseeds,
            )
            failed = [c for c in r.checks if c.status == ck.FAIL]
            if failed:
                raise CatalogError(
                    "checks failed: " + "; ".join(f"[{c.id}] {c.detail}" for c in failed)
                )

            # community endorsements (revocation-aware, revision-bound)
            try:
                count, _valid, problems = en.count_endorsements(m, catalog_source, revoked=revoked)
            except Exception as e:  # noqa: BLE001
                count, problems = 0, [str(e)]

            report.append(
                {
                    "modelId": model_id,
                    "revision": m["revision"],
                    "ok": True,
                    "files": len(m["files"]),
                    "totalSize": sum(f["size"] for f in m["files"]),
                    "checks": r.summary,
                    "endorsements": count,
                    "endorsementProblems": problems,
                    "webseeds": [
                        {
                            "url": ws,
                            "ok": True,
                            "note": next(
                                (c.detail for c in r.checks if c.id == "webseed-floor"), ""
                            ),
                        }
                        for ws in m.get("webseeds") or []
                    ]
                    if check_webseeds
                    else [],
                }
            )
        except Exception as e:  # noqa: BLE001
            report.append({"modelId": model_id, "ok": False, "error": str(e)})
    return report
