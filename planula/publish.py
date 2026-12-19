"""The publish pipeline (pack), shared by the CLI and the web UI.

pack_model(content, name, license, ...) → torrent + signed manifest + SHA256SUMS
in an output dir, ready for `catalog add` or direct sharing.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

from . import fsutil, hf_cache, keys
from . import manifest as mf
from . import torrent as tr


class PublishError(Exception):
    pass


@dataclass
class PackResult:
    out_dir: Path
    torrent_path: Path
    manifest_path: Path
    creation: object = None
    manifest: dict = field(default_factory=dict)
    files: list = field(default_factory=list)
    elapsed: float = 0.0
    verification_path: Path | None = None
    report: object = None

    @property
    def exec_risk_files(self) -> list[dict]:
        return [f for f in self.files if f.get("execRisk")]


def pack_model(
    content: Path,
    *,
    name: str,
    license_spdx: str,
    webseeds: list[str] | None = None,
    base_model: str | None = None,
    description: str = "",
    v2_only: bool = False,
    allow_restricted: bool = False,
    out: Path | None = None,
    upstream: dict | None = None,
    version: int | None = 1,
    expires: str | None = None,
    freshness_days: int | None = None,
    publisher: dict | None = None,
    signing_key=None,
    auto_keygen: bool = True,
    progress=None,
) -> PackResult:
    """Pack a content dir/file into a torrent + signed manifest.

    progress(piece_index) is called during hashing, if given. Raises
    PublishError on any gate failure (license, model id, content).
    """
    if "/" not in name:
        raise PublishError(f"--name must look like org/name, got {name!r}")
    org, _ = name.split("/", 1)
    if license_spdx in mf.RESTRICTED_LICENSES and not allow_restricted:
        raise PublishError(
            f"{license_spdx} requires --allow-restricted and LICENSE/NOTICE files in the payload"
        )

    content = Path(content).expanduser().resolve()
    if not content.exists():
        raise PublishError(f"content path does not exist: {content}")

    # A symlink hashes as its target but ships as itself: the signature would
    # vouch for bytes the downloader never receives. Refuse before hashing.
    if content.is_symlink():
        raise PublishError(f"content path is a symlink: {content}")
    if content.is_dir():
        links = [p for p in content.rglob("*") if p.is_symlink()]
        if links:
            shown = ", ".join(str(p.relative_to(content)) for p in links[:3])
            raise PublishError(
                f"payload contains {len(links)} symlink(s) ({shown}) — replace them "
                "with real files; a link would be signed but not shipped"
            )

    if license_spdx in mf.RESTRICTED_LICENSES:
        names = {p.name.upper() for p in mf.scan_files(content)}
        missing = {"LICENSE", "NOTICE"} - names
        if missing:
            raise PublishError(
                f"{license_spdx} requires {' and '.join(sorted(missing))} in the payload "
                "(redistribution conditions are mechanical, not aspirational)"
            )

    if signing_key is None or publisher is None:
        try:
            publisher = publisher or keys.load_publisher()
            signing_key = signing_key or keys.load_signing_key()
        except FileNotFoundError:
            if not auto_keygen:
                raise
            publisher = keys.keygen()
            signing_key = keys.load_signing_key()

    if out is None:
        out = Path.cwd() / f"{name.replace('/', '__')}.planula"
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)

    start = time.time()
    creation = tr.create_torrent(
        content,
        model_id=name,
        webseeds=webseeds,
        v2_only=v2_only,
        progress=progress,
    )
    torrent_path = out / f"{creation.name}.torrent"
    fsutil.atomic_write_bytes(torrent_path, creation.torrent_bytes)

    files = mf.build_file_entries(content, torrent_name=creation.name)
    try:
        m = mf.build_manifest(
            model_id=name,
            files=files,
            license_spdx=license_spdx,
            magnet=creation.magnet,
            webseeds=webseeds,
            description=description,
            base_model=base_model,
            org=org,
            publisher_pubkey_b64=publisher["public"],
            allow_restricted=allow_restricted,
            upstream=upstream or hf_cache.upstream_of(content),
            version=version,
            expires=expires,
            freshness_days=freshness_days,
        )
    except mf.ManifestError as e:
        raise PublishError(str(e)) from e
    mf.sign_manifest(m, signing_key)
    manifest_path = mf.save_manifest(m, out / "manifest.json")
    fsutil.atomic_write_text(out / "SHA256SUMS", mf.sums_text(files))

    # verification report ships with the pack: deep checks ran on the real
    # bytes at pack time (webseeds aren't probed here — they may not be
    # uploaded yet; the catalog gate probes them). Manifest paths are
    # torrent-relative (<name>/<file>), so the content root for path
    # resolution is the content's parent.
    from . import checks as ck

    report = ck.run_checks(
        m,
        content_dir=content.parent,
        torrent_file=torrent_path,
        check_webseeds=False,
        tofu=False,
    )
    fsutil.atomic_write_json(out / "verification.json", report.as_dict())

    return PackResult(
        out_dir=out,
        torrent_path=torrent_path,
        manifest_path=manifest_path,
        creation=creation,
        manifest=m,
        files=files,
        elapsed=time.time() - start,
        verification_path=out / "verification.json",
        report=report,
    )
