"""Verify a pack without BitTorrent — local bytes or an HF cache snapshot.

`planula verify` lives in a CLI that imports libtorrent when it loads, because
packing and seeding need it. Verification does not: a signature, a signed file
list and the payload are enough. This entry point exists for the machines where
libtorrent cannot be installed (CPython 3.14, Windows arm64, a locked-down audit
host) and for the reader who would rather check a release with three libraries
than seventeen.

    python -m planula.verify ./acme__mymodel.planula
    python -m planula.verify ./downloads/acme__mymodel --manifest ./manifest.json
    python -m planula.verify hf://acme/mymodel@<rev> --manifest ./manifest.json

The last form checks bytes already in the Hugging Face cache — pointed at by
``$HF_HUB_CACHE`` / ``$HF_HOME`` (or ``~/.cache/huggingface/hub``) — against a
published manifest. It needs no peer, no swarm and (with ``--manifest``) no
catalog. Snapshot symlinks are accepted only when they point at regular files
in that cache entry's own ``blobs/`` directory, and every signed hash still has
to match. A ``rev`` may be a 40-hex Hugging Face commit, a 16-hex Planula
revision slot, or a branch name resolved through ``refs/<branch>`` (usually
``main``).

It needs `pynacl` and `rfc8785`. Nothing else.

Without libtorrent it cannot compare the `.torrent` to the manifest, which is
the check that stops a catalog handing you the right manifest and somebody
else's swarm. That check is skipped and *said* to be skipped — the summary line
changes and so does the exit path — because a verifier that silently runs
fourteen of fifteen checks is the failure mode the whole suite is written
against.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from . import catalog as cat
from . import checks as ck
from . import content as ct
from . import fsutil, hf_cache
from . import manifest as mf

ICON = {ck.PASS: "pass", ck.WARN: "warn", ck.FAIL: "FAIL", ck.SKIP: "skip"}
HF_PREFIX = "hf://"
HF_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class VerifyError(Exception):
    """A target or manifest could not be resolved (exit 2, not a check result)."""


@dataclass
class ResolvedTarget:
    manifest: dict
    content: ct.ContentLayout | None = None
    torrent_file: str | None = None
    source: str | None = None
    catalog_model_id: str | None = None
    hf_repo: str | None = None
    hf_revision: str | None = None
    snapshot: Path | None = None


def _load_manifest_file(path: Path | str) -> dict:
    p = Path(path).expanduser()
    if not p.is_file():
        raise VerifyError(f"manifest not found: {p}")
    try:
        return mf.load_manifest(p)
    except (OSError, ValueError, mf.ManifestError) as e:
        raise VerifyError(f"cannot read manifest {p}: {e}") from e


def parse_hf_target(target: str) -> tuple[str, str, str]:
    """Parse ``hf://org/model@rev`` -> (repo_id, rev, kind).

    ``kind`` is ``slot`` for a 16-hex Planula revision or 40-hex HF commit, and
    ``ref`` for a branch name (resolved through the cache's ``refs/`` file).
    """
    if not target.startswith(HF_PREFIX):
        raise VerifyError(f"not an hf:// target: {target!r}")
    rest = target[len(HF_PREFIX) :]
    if "@" not in rest:
        raise VerifyError(f"hf:// target must look like hf://org/model@revision: {target!r}")
    repo, _, rev = rest.rpartition("@")
    if not repo or not rev:
        raise VerifyError(f"hf:// target must look like hf://org/model@revision: {target!r}")
    if "\n" in repo or "\n" in rev or not hf_cache.REPO_ID_RE.fullmatch(repo):
        raise VerifyError(f"unsafe or invalid Hugging Face repo id: {repo!r}")
    if hf_cache.REVISION_RE.fullmatch(rev) or hf_cache.HF_COMMIT_RE.fullmatch(rev):
        return repo, rev, "slot"
    if HF_REF_RE.fullmatch(rev) and rev not in (".", ".."):
        return repo, rev, "ref"
    raise VerifyError(
        f"unsupported hf:// revision {rev!r}: expected a 16-hex Planula revision, "
        "a 40-hex Hugging Face commit, or a branch name"
    )


def _resolve_hf_slot(model_dir: Path, rev: str, kind: str) -> str:
    if kind == "slot":
        return rev
    refs_dir = model_dir / "refs"
    if refs_dir.is_symlink():
        raise VerifyError(f"refusing symlinked HF cache refs directory: {refs_dir}")
    raw_ref = refs_dir / rev
    if raw_ref.is_symlink():
        raise VerifyError(f"refusing symlinked HF cache ref: {raw_ref}")
    try:
        ref_path = fsutil.safe_join(model_dir, f"refs/{rev}")
    except ValueError as e:
        raise VerifyError(f"unsafe HF cache ref {rev!r}: {e}") from e
    if not ref_path.is_file():
        raise VerifyError(
            f"hf:// branch {rev!r} is not in the cache ({model_dir / 'refs' / rev} missing)"
        )
    try:
        if ref_path.stat().st_size > 256:
            raise VerifyError(f"HF cache ref refs/{rev} is implausibly large")
        slot = ref_path.read_text(encoding="utf-8").strip()
    except OSError as e:
        raise VerifyError(f"could not read HF cache ref refs/{rev}: {e}") from e
    if not (hf_cache.REVISION_RE.fullmatch(slot) or hf_cache.HF_COMMIT_RE.fullmatch(slot)):
        raise VerifyError(f"HF cache ref refs/{rev} names an unsafe revision: {slot!r}")
    return slot


def resolve_hf_snapshot(
    repo_id: str, rev: str, kind: str, *, cache_dir: Path | None = None
) -> tuple[str, Path, Path]:
    """Find the cached snapshot directory for repo@rev.

    Returns (slot, snapshot_dir, model_cache_root). Never follows a symlink out
    of the cache entry.
    """
    cache_base = Path(cache_dir) if cache_dir is not None else hf_cache.hf_hub_cache_dir()
    cache_base = cache_base.expanduser()
    model_dir = cache_base / f"models--{repo_id.replace('/', '--')}"
    try:
        if model_dir.is_symlink():
            raise VerifyError(f"refusing symlinked Hugging Face cache entry: {model_dir}")
        if not model_dir.is_dir():
            raise VerifyError(
                f"no Hugging Face cache entry for {repo_id} at {model_dir} — download the "
                "model first, or set HF_HUB_CACHE / HF_HOME to the cache that holds it"
            )
        slot = _resolve_hf_slot(model_dir, rev, kind)
        snapshots = model_dir / "snapshots"
        if snapshots.is_symlink():
            raise VerifyError(f"refusing symlinked snapshots directory: {snapshots}")
        raw_snapshot = snapshots / slot
        if raw_snapshot.is_symlink():
            raise VerifyError(f"refusing symlinked snapshot directory: {raw_snapshot}")
        if not raw_snapshot.is_dir():
            raise VerifyError(
                f"HF cache snapshot not found for {repo_id}@{rev}: {raw_snapshot} "
                f"(looked for revision slot {slot!r})"
            )
        if not fsutil.is_within(snapshots, raw_snapshot):
            raise VerifyError(f"HF cache snapshot escapes {snapshots}: {raw_snapshot}")
    except OSError as e:
        raise VerifyError(f"cannot read Hugging Face cache entry for {repo_id}: {e}") from e
    return slot, raw_snapshot, model_dir


def _manifest_from_catalog(catalog_source: str | None, repo_id: str, target: str) -> dict:
    if not catalog_source:
        raise VerifyError(
            f"no manifest for {target} — pass --manifest <manifest.json> (no catalog needed)"
        )
    try:
        m, _entry, revoked = cat.resolve_manifest(catalog_source, repo_id)
    except Exception as e:  # noqa: BLE001 — any lookup failure means no manifest here
        raise VerifyError(
            f"no manifest for {target} in catalog {catalog_source}: {e} — "
            "pass --manifest <manifest.json> (a catalog is not required)"
        ) from e
    try:
        cat.check_not_revoked(m, revoked)
    except cat.CatalogError as e:
        raise VerifyError(str(e)) from e
    return m


def resolve_hf_target(
    target: str,
    *,
    manifest_path: Path | str | None = None,
    catalog_source: str | None = None,
    cache_dir: Path | None = None,
) -> ResolvedTarget:
    repo, rev, kind = parse_hf_target(target)
    slot, raw_snapshot, model_dir = resolve_hf_snapshot(repo, rev, kind, cache_dir=cache_dir)
    if manifest_path is not None:
        manifest = _load_manifest_file(manifest_path)
        source = str(Path(manifest_path).expanduser())
    else:
        manifest = _manifest_from_catalog(catalog_source, repo, target)
        source = f"catalog {catalog_source}"
    if hf_cache.REVISION_RE.fullmatch(slot) and manifest.get("revision") != slot:
        raise VerifyError(
            f"hf:// snapshot slot {slot} does not match manifest revision "
            f"{manifest.get('revision')!r}"
        )
    try:
        path_map = ct.manifest_repo_paths(manifest, repo_id=repo)
        layout = ct.ContentLayout.hf(raw_snapshot, model_dir, path_map)
    except (ct.ContentError, ValueError) as e:
        raise VerifyError(f"cannot map the manifest to the HF snapshot: {e}") from e
    return ResolvedTarget(
        manifest=manifest,
        content=layout,
        torrent_file=None,
        source=source,
        hf_repo=repo,
        hf_revision=slot,
        snapshot=layout.root,
    )


def _infer_pack_content_layout(pack_dir: Path, manifest: dict) -> ct.ContentLayout | None:
    """Find the packed payload, beside the pack dir or inside it.

    The normal pack layout keeps the manifest dir beside the torrent payload
    (``payload/`` as a sibling). If a manifest sits in the same directory as
    the download, that directory is the content root instead. Prefer the root
    that holds more of the signed files; count symlinks and unreadable entries
    as present so a hostile layout fails in the digest check rather than
    silently skipping it.
    """
    files = manifest.get("files") or []
    best: tuple[int, ct.ContentLayout] | None = None
    for root in (pack_dir.parent, pack_dir):
        try:
            layout = ct.local_layout_for_manifest(root, manifest)
        except ct.ContentError:
            continue
        present = 0
        for f in files:
            rel = str(f.get("path", ""))
            try:
                raw = layout.raw_path_for(rel)
            except (ValueError, fsutil.PathEscapeError):
                continue
            try:
                if os.path.lexists(raw):
                    present += 1
            except OSError:
                pass
        if present > 0 and (best is None or present > best[0]):
            best = (present, layout)
    return best[1] if best is not None else None


def _content_from_dir(root: Path, manifest: dict) -> ct.ContentLayout:
    try:
        return ct.local_layout_for_manifest(root, manifest)
    except ct.ContentError as e:
        raise VerifyError(str(e)) from e


def resolve_local_target(
    target: str | Path,
    *,
    manifest_path: Path | str | None = None,
    content_dir: Path | str | None = None,
) -> ResolvedTarget:
    t = Path(target).expanduser()
    if not t.exists():
        raise VerifyError(f"no such path: {t}")

    content: ct.ContentLayout | None = None
    torrent_file: str | None = None
    if t.is_dir():
        if manifest_path is not None:
            manifest = _load_manifest_file(manifest_path)
            if content_dir is not None:
                cdir = Path(content_dir).expanduser()
                if not cdir.is_dir():
                    raise VerifyError(f"--content {cdir} is not a directory")
                content = _content_from_dir(cdir, manifest)
            else:
                # An explicit manifest means this is the content directory. Do
                # not fall back to "pack only, no payload": missing files must
                # be a failure, not a skipped deep check.
                content = _content_from_dir(t, manifest)
                torrents = sorted(t.glob("*.torrent"))
                torrent_file = str(torrents[0]) if torrents else None
        elif (t / "manifest.json").is_file():
            manifest = _load_manifest_file(t / "manifest.json")
            if content_dir is not None:
                cdir = Path(content_dir).expanduser()
                if not cdir.is_dir():
                    raise VerifyError(f"--content {cdir} is not a directory")
                content = _content_from_dir(cdir, manifest)
            else:
                content = _infer_pack_content_layout(t, manifest)
            torrents = sorted(t.glob("*.torrent"))
            torrent_file = str(torrents[0]) if torrents else None
        else:
            raise VerifyError(f"{t} has no manifest.json — pass --manifest")
    else:
        if manifest_path is not None:
            manifest = _load_manifest_file(manifest_path)
            root = Path(content_dir).expanduser() if content_dir is not None else t.parent
            if not root.is_dir():
                raise VerifyError(f"--content {root} is not a directory")
            content = _content_from_dir(root, manifest)
        else:
            # A manifest file as the target: verify the document itself.
            manifest = _load_manifest_file(t)
            if content_dir is not None:
                cdir = Path(content_dir).expanduser()
                if not cdir.is_dir():
                    raise VerifyError(f"--content {cdir} is not a directory")
                content = _content_from_dir(cdir, manifest)
    return ResolvedTarget(
        manifest=manifest,
        content=content,
        torrent_file=torrent_file,
    )


def resolve_target(
    target: str,
    *,
    manifest_path: Path | str | None = None,
    content_dir: Path | str | None = None,
    catalog_source: str | None = None,
) -> ResolvedTarget:
    if target.startswith(HF_PREFIX):
        if content_dir is not None:
            raise VerifyError(
                "--content is not used with an hf:// target (its snapshot is the content)"
            )
        return resolve_hf_target(target, manifest_path=manifest_path, catalog_source=catalog_source)
    return resolve_local_target(target, manifest_path=manifest_path, content_dir=content_dir)


def _parse(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="python -m planula.verify",
        description="Verify a signed model pack without libtorrent.",
    )
    p.add_argument(
        "target",
        help="Packed directory, a content directory with --manifest, or hf://org/model@rev",
    )
    p.add_argument(
        "--manifest",
        help="manifest.json when the target has none (required for hf:// without a catalog)",
    )
    p.add_argument("--content", help="Payload directory for the deep checks (default: infer)")
    p.add_argument(
        "--catalog",
        help="Catalog dir or index.json URL used to look up a manifest for an hf:// target",
    )
    p.add_argument("--json", action="store_true", help="Machine-readable report")
    p.add_argument(
        "--no-webseed-check",
        action="store_true",
        help="Skip the HTTP Range probe of the webseeds",
    )
    p.add_argument(
        "--no-upstream-check",
        action="store_true",
        help="Skip the check of a signed upstream revision against Hugging Face",
    )
    p.add_argument(
        "--allow-private-webseeds",
        action="store_true",
        help="Let the probe reach loopback/private addresses (a LAN mirror)",
    )
    p.add_argument(
        "--accept-new-key",
        action="store_true",
        help="Accept a publisher key that differs from the pinned one (rotation)",
    )
    p.add_argument(
        "--no-pin",
        action="store_true",
        help="Do not read or write the pin store: check the signature only. "
        "Use this on a host whose home directory should stay untouched, and "
        "understand that a valid signature by a different key then passes",
    )
    return p.parse_args(argv)


def _print(
    report: ck.Report,
    manifest: dict,
    torrent_checked: bool,
    resolved: ResolvedTarget | None = None,
) -> None:
    rows = [(c.title, ICON.get(c.status, c.status), c.detail) for c in report.checks]
    width = max(len(r[0]) for r in rows)
    print(f"verification — {manifest.get('modelId')} rev {str(manifest.get('revision'))[:8]}")
    print(f"manifestDigest {manifest.get('manifestDigest') or '(none — pre-digest manifest)'}")
    if resolved is not None and resolved.snapshot is not None:
        print(f"snapshot {resolved.snapshot}")
    print()
    for title, status, detail in rows:
        first = True
        for line in str(detail).splitlines() or [""]:
            if first:
                print(f"  {status:<4}  {title:<{width}}  {line}")
                first = False
            else:
                print(f"        {'':<{width}}  {line}")
    print()
    s = report.summary
    print(
        f"{s.get('pass', 0)} passed, {s.get('warn', 0)} warned, "
        f"{s.get('fail', 0)} failed, {s.get('skip', 0)} skipped"
    )
    if not torrent_checked:
        print(
            "\ntorrent-match did not run: libtorrent is not installed, or there is no "
            ".torrent\nnext to the manifest. The bytes are checked against the signed file "
            "list; the\n.torrent was not compared to it, so this says nothing about which "
            "swarm the\ncatalog points at."
        )


def main(argv: list[str] | None = None) -> int:
    args = _parse(argv)
    try:
        resolved = resolve_target(
            args.target,
            manifest_path=args.manifest,
            content_dir=args.content,
            catalog_source=args.catalog,
        )
    except (VerifyError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    manifest = resolved.manifest

    torrent_file = resolved.torrent_file
    # No libtorrent means no torrent check. Passing the file anyway would turn
    # "cannot run" into FAIL, and this entry point exists precisely for the
    # machines that cannot run it.
    if torrent_file and importlib.util.find_spec("libtorrent") is None:
        torrent_file = None

    report = ck.run_checks(
        manifest,
        content_layout=resolved.content,
        torrent_file=torrent_file,
        check_webseeds=not args.no_webseed_check,
        check_upstream=not args.no_upstream_check,
        allow_private_webseeds=args.allow_private_webseeds,
        tofu=not args.no_pin,
        accept_new_key=args.accept_new_key,
    )

    if args.json:
        print(json.dumps(report.as_dict(), indent=2))
    else:
        _print(report, manifest, torrent_checked=torrent_file is not None, resolved=resolved)
    return 0 if report.ok() else 1


if __name__ == "__main__":
    sys.exit(main())
