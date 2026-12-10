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

import json
import shutil
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urljoin

from . import manifest as mf
from .keys import key_id  # noqa: F401 (re-export convenience)

INDEX_NAME = "index.json"
REVOKED_NAME = "revoked.json"


class CatalogError(Exception):
    pass


class RevokedKeyError(CatalogError):
    pass


# --- loading -----------------------------------------------------------------


def _is_url(source: str) -> bool:
    return source.startswith(("http://", "https://"))


def _read(source: str) -> str:
    if _is_url(source):
        with urllib.request.urlopen(source, timeout=15) as resp:
            return resp.read().decode()
    p = Path(source).expanduser()
    if not p.is_file():
        raise CatalogError(f"no such file: {p}")
    return p.read_text()


def _resolve_path(catalog_source: str, rel: str) -> str:
    """Resolve a catalog-relative manifest path against a dir or a URL root."""
    if _is_url(catalog_source):
        root = catalog_source if catalog_source.endswith("/") else catalog_source + "/"
        return urljoin(root, rel)
    if _is_url(rel):
        return rel
    return str(Path(catalog_source).expanduser() / rel)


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
    index = json.loads(text)
    if index.get("schemaVersion") != 1:
        raise CatalogError(f"unsupported catalog schemaVersion: {index.get('schemaVersion')!r}")
    return index


def load_revoked(catalog_source: str) -> list[dict]:
    try:
        if _is_url(catalog_source):
            base = (
                catalog_source
                if catalog_source.endswith(INDEX_NAME)
                else catalog_source.rstrip("/") + "/"
            )
            text = _read(urljoin(base, REVOKED_NAME))
        else:
            p = Path(catalog_source).expanduser()
            path = p if p.name == REVOKED_NAME else p / REVOKED_NAME
            text = _read(str(path))
        return json.loads(text).get("revoked", [])
    except (CatalogError, OSError, urllib.error.URLError):
        return []  # no revocation list = nothing revoked


def is_revoked(key_id_value: str, revoked: list[dict]) -> dict | None:
    for r in revoked:
        if r.get("keyId") == key_id_value:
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
    resolved = _resolve_path(catalog_source, rel)
    if not _is_url(resolved):
        return resolved if Path(resolved).is_file() else None
    from .keys import DEFAULT_DIR

    cache = Path(cache_dir) if cache_dir else DEFAULT_DIR / "torrents"
    cache.mkdir(parents=True, exist_ok=True)
    name = rel.rsplit("/", 1)[-1]
    dest = cache / name
    if not dest.is_file():
        with urllib.request.urlopen(resolved, timeout=30) as resp:
            dest.write_bytes(resp.read())
    return str(dest)


def verify_torrent_matches(torrent_file: str, manifest: dict) -> None:
    """Cross-check the catalog's .torrent against the signed manifest's
    magnet (btih). A tampered catalog could swap the torrent file; this fails
    fast instead of after a full download."""
    import re

    magnet = manifest.get("magnet") or ""
    mo = re.search(r"btih:([0-9a-f]{40})", magnet)
    if not mo:
        return  # v2-only magnet: file hashes still verify post-download
    btih = mo.group(1)
    import libtorrent as lt

    ti = lt.torrent_info(str(torrent_file))
    ih = ti.info_hashes()
    v1 = str(ih.v1) if ih.has_v1() else None
    if v1 and v1 != btih:
        raise CatalogError(
            f"catalog torrent does not match the signed manifest "
            f"(torrent v1 {v1}, manifest btih {btih})"
        )


def find_entry(index: dict, model_id: str) -> dict:
    for e in index.get("models", []):
        if e.get("modelId") == model_id:
            return e
    raise CatalogError(
        f"model {model_id!r} not in catalog ({len(index.get('models', []))} models indexed)"
    )


def resolve_manifest(catalog_source: str, model_id: str) -> tuple[dict, dict, list[dict]]:
    """-> (manifest, index entry, revoked list). Caller must still verify."""
    index = load_index(catalog_source)
    entry = find_entry(index, model_id)
    revoked = load_revoked(catalog_source)
    manifest_path = entry.get("manifestPath") or entry.get("manifestUrl")
    if not manifest_path:
        raise CatalogError(f"catalog entry for {model_id} has no manifestPath")
    manifest = json.loads(_read(_resolve_path(catalog_source, manifest_path)))
    return manifest, entry, revoked


def check_not_revoked(manifest: dict, revoked: list[dict]) -> None:
    publisher = manifest.get("publisher") or {}
    kid = publisher.get("keyId")
    if kid:
        hit = is_revoked(kid, revoked)
        if hit:
            raise RevokedKeyError(
                f"publisher key {kid} is REVOKED ({hit.get('reason', 'no reason given')}) — "
                "refusing to use this manifest"
            )


# --- building a catalog ----------------------------------------------------------


def init(catalog_dir: Path) -> Path:
    catalog_dir = Path(catalog_dir).expanduser()
    (catalog_dir / "manifests").mkdir(parents=True, exist_ok=True)
    index_path = catalog_dir / INDEX_NAME
    if not index_path.exists():
        index_path.write_text(json.dumps({"schemaVersion": 1, "models": []}, indent=2) + "\n")
    revoked_path = catalog_dir / REVOKED_NAME
    if not revoked_path.exists():
        revoked_path.write_text(json.dumps({"schemaVersion": 1, "revoked": []}, indent=2) + "\n")
    return catalog_dir


def add(catalog_dir: Path, packed_dir: Path) -> dict:
    """Add a `planula pack` output dir to a local catalog. Returns the entry."""
    catalog_dir = init(Path(catalog_dir).expanduser())
    packed_dir = Path(packed_dir).expanduser()
    m = mf.load_manifest(packed_dir / "manifest.json")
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
        "keyId": (m.get("publisher") or {}).get("keyId"),
        "addedAt": datetime.now(UTC).isoformat(),
    }
    dest = catalog_dir / entry["manifestPath"]
    if dest.exists() and json.loads(dest.read_text()).get("revision") != m["revision"]:
        raise CatalogError(
            f"{dest} already holds a different revision — delete it first if "
            "this is a deliberate replacement"
        )
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(packed_dir / "manifest.json", dest)
    # the pack-time verification report rides along (deep checks ran on the
    # real bytes when the publisher packed; this gate re-runs what it can)
    if (packed_dir / "verification.json").is_file():
        entry["verificationPath"] = f"verifications/{safe_name}.json"
        vdest = catalog_dir / entry["verificationPath"]
        vdest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(packed_dir / "verification.json", vdest)
    # the .torrent rides along: magnet metadata can only come from peers/DHT,
    # never from a webseed (BEP 19 serves pieces), so the catalog also serves
    # the metainfo for zero-peer webseed-only swarms
    torrents = sorted(Path(packed_dir).glob("*.torrent"))
    if torrents:
        tdest = catalog_dir / entry["torrentPath"]
        tdest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(torrents[0], tdest)
    else:
        entry["torrentPath"] = None
    index = load_index(str(catalog_dir))
    models = [e for e in index["models"] if e["modelId"] != m["modelId"]]
    models.append(entry)
    models.sort(key=lambda e: e["modelId"])
    index["models"] = models
    (catalog_dir / INDEX_NAME).write_text(json.dumps(index, indent=2) + "\n")
    return entry


def revoke(catalog_dir: Path, key_id_value: str, reason: str) -> dict:
    catalog_dir = init(Path(catalog_dir).expanduser())
    path = catalog_dir / REVOKED_NAME
    data = json.loads(path.read_text() or "{}")
    revoked = data.get("revoked", [])
    if any(r.get("keyId") == key_id_value for r in revoked):
        raise CatalogError(f"{key_id_value} is already revoked")
    entry = {
        "keyId": key_id_value,
        "reason": reason,
        "revokedAt": datetime.now(UTC).isoformat(),
    }
    revoked.append(entry)
    data["revoked"] = revoked
    path.write_text(json.dumps(data, indent=2) + "\n")
    return entry


# --- verification (the CI gate) ----------------------------------------------------


def _probe_webseed(webseed_root: str, first_file_path: str) -> tuple[bool, str]:
    """A webseed is usable iff it serves torrent-relative paths with Range
    support (M0 finding: v2/hybrid needs 206s, not full-body 200s)."""
    url = webseed_root.rstrip("/") + "/" + first_file_path.lstrip("/")
    req = urllib.request.Request(url, headers={"Range": "bytes=0-0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            code = resp.getcode()
            accepts = resp.headers.get("Accept-Ranges") or (
                "content-range" in {k.lower() for k in resp.headers}
            )
            resp.read(1)
            if code in (200, 206):
                if code == 206 or accepts:
                    return True, f"range ok (HTTP {code})"
                return False, f"no range support (HTTP {code}, no Accept-Ranges)"
            return False, f"HTTP {code}"
    except Exception as e:  # noqa: BLE001
        return False, str(e)


def verify(catalog_source: str, *, check_webseeds: bool = True) -> list[dict]:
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
            m = json.loads(_read(_resolve_path(catalog_source, manifest_path)))
            # consistency with the index
            if m.get("modelId") != model_id:
                raise CatalogError(
                    f"modelId mismatch: index says {model_id}, manifest says {m.get('modelId')}"
                )
            if entry.get("revision") and entry.get("revision") != m.get("revision"):
                raise CatalogError("revision mismatch between index and manifest")
            if entry.get("keyId") and entry.get("keyId") != (m.get("publisher") or {}).get("keyId"):
                raise CatalogError("publisher keyId mismatch between index and manifest")
            check_not_revoked(m, revoked)

            # the checks suite (signature, license, payload paths, exec-risk,
            # webseed floor with size match, torrent btih)
            torrent_file = resolve_torrent_file(catalog_source, entry)
            r = ck.run_checks(
                m,
                torrent_file=torrent_file,
                check_webseeds=check_webseeds,
                tofu=False,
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
