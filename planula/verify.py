"""Verify a pack without BitTorrent.

`planula verify` lives in a CLI that imports libtorrent when it loads, because
packing and seeding need it. Verification does not: a signature, a signed file
list and the payload are enough. This entry point exists for the machines where
libtorrent cannot be installed (CPython 3.14, Windows arm64, a locked-down audit
host) and for the reader who would rather check a release with three libraries
than seventeen.

    python -m planula.verify ./acme__mymodel.planula
    python -m planula.verify ./downloads/acme__mymodel --content ./downloads

It needs `pynacl` and `rfc8785`. Nothing else.

What it cannot do is compare the `.torrent` to the manifest, which is the check
that stops a catalog handing you the right manifest and somebody else's swarm.
That check is skipped here and *said* to be skipped — the summary line changes
and so does the exit path — because a verifier that silently runs thirteen of
fourteen checks is the failure mode the whole suite is written against.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

from . import checks as ck
from . import manifest as mf

ICON = {ck.PASS: "pass", ck.WARN: "warn", ck.FAIL: "FAIL", ck.SKIP: "skip"}


def _parse(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="python -m planula.verify",
        description="Verify a signed model pack without libtorrent.",
    )
    p.add_argument("target", help="Packed directory, or a download directory with a manifest")
    p.add_argument("--manifest", help="manifest.json when the target has none")
    p.add_argument("--content", help="Payload directory for the deep checks (default: infer)")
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


def _single_file_payload(manifest: dict, root: Path) -> bool:
    """A flat single-file pack spells its payload bare ("model.gguf"), so the
    content root is the pack's parent and there is no name directory to look
    for. Without this, `verify` on such a pack skipped every deep check."""
    files = manifest.get("files") or []
    return bool(files) and all((root / f["path"]).is_file() for f in files)


def _resolve(args: argparse.Namespace) -> tuple[dict, Path | None]:
    target = Path(args.target).expanduser()
    if not target.exists():
        raise SystemExit(f"no such path: {target}")

    manifest = None
    content = Path(args.content).expanduser() if args.content else None
    if target.is_dir():
        candidate = target / "manifest.json"
        if candidate.is_file():
            manifest = mf.load_manifest(candidate)
            tops = {
                Path(f["path"]).parts[0]
                for f in manifest["files"]
                if len(Path(f["path"]).parts) > 1
            }
            named_pack = len(tops) == 1 and (target.parent / next(iter(tops))).is_dir()
            flat_pack = not tops and _single_file_payload(manifest, target.parent)
            if content is None and (named_pack or flat_pack):
                content = target.parent
        elif args.manifest:
            manifest = mf.load_manifest(Path(args.manifest).expanduser())
        else:
            raise SystemExit(f"{target} has no manifest.json — pass --manifest")
    else:
        manifest = mf.load_manifest(target)

    if args.manifest and content is None:
        content = target if target.is_dir() else None
    if content is not None and not content.is_dir():
        raise SystemExit(f"--content {content} is not a directory")
    return manifest, content


def _print(report: ck.Report, manifest: dict, torrent_checked: bool) -> None:
    rows = [(c.title, ICON.get(c.status, c.status), c.detail) for c in report.checks]
    width = max(len(r[0]) for r in rows)
    print(f"verification — {manifest.get('modelId')} rev {str(manifest.get('revision'))[:8]}")
    print(f"manifestDigest {manifest.get('manifestDigest') or '(none — pre-digest manifest)'}")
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
    manifest, content = _resolve(args)

    torrents = []
    if args.manifest is None and Path(args.target).expanduser().is_dir():
        torrents = sorted(Path(args.target).expanduser().glob("*.torrent"))
    torrent_file = str(torrents[0]) if torrents else None
    # No libtorrent means no torrent check. Passing the file anyway would turn
    # "cannot run" into FAIL, and this entry point exists precisely for the
    # machines that cannot run it.
    if torrent_file and importlib.util.find_spec("libtorrent") is None:
        torrent_file = None

    report = ck.run_checks(
        manifest,
        content_dir=content,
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
        _print(report, manifest, torrent_checked=torrent_file is not None)
    return 0 if report.ok() else 1


if __name__ == "__main__":
    sys.exit(main())
