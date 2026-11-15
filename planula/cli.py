"""Planula CLI — every download founds a reef."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from . import __version__
from . import engine, hf_cache, keys, manifest as mf, torrent as tr

app = typer.Typer(
    help="Open-weight AI models, distributed by swarm. Every download founds a reef.",
    no_args_is_help=True,
    add_completion=False,
)
console = Console()
err = Console(stderr=True)

DEFAULT_DOWNLOADS = Path.home() / ".planula" / "downloads"


def _ensure_publisher() -> dict:
    try:
        return keys.load_publisher()
    except FileNotFoundError:
        with console.status("No publisher key found — generating one..."):
            rec = keys.keygen()
        console.print(
            f"[green]✓[/green] Generated publisher key {rec['keyId']} "
            f"at {keys.KEY_FILE}"
        )
        return rec


def _parse_peers(peers: list[str] | None) -> list[tuple[str, int]]:
    out = []
    for p in peers or []:
        host, _, port = p.partition(":")
        if not port.isdigit():
            err.print(f"[red]bad --peer (want host:port): {p}[/red]")
            raise typer.Exit(2)
        out.append((host, int(port)))
    return out


def _progress_line(st) -> None:
    state = {
        1: "checking", 2: "meta", 3: "downloading", 4: "finished", 5: "seeding",
    }.get(int(st.state), str(st.state))
    bar_len = 24
    filled = int((st.progress or 0) * bar_len)
    bar = "█" * filled + "░" * (bar_len - filled)
    line = (
        f"\r  {bar} {st.progress*100:5.1f}%  ↓{st.download_rate/1e6:6.1f}MB/s "
        f"↑{st.upload_rate/1e6:5.1f}MB/s  peers:{st.num_peers:<3} {state:<12}"
    )
    sys.stderr.write(line)
    sys.stderr.flush()


# --- commands ---------------------------------------------------------------


@app.command()
def keygen() -> None:
    """Generate a publisher ed25519 keypair (~/.planula/keys/publisher.json)."""
    if keys.KEY_FILE.exists():
        err.print(f"[yellow]publisher key already exists: {keys.KEY_FILE}[/yellow]")
        raise typer.Exit(1)
    rec = keys.keygen()
    console.print(f"[green]✓[/green] Publisher key: {rec['keyId']}")
    console.print(f"  private: {keys.KEY_FILE} (keep secret)")


@app.command()
def pack(
    content: Path = typer.Argument(..., help="Model directory or single file (e.g. a .gguf)"),
    name: str = typer.Option(..., "--name", help="Model id, org/name (e.g. qwen/qwen3-8b-gguf)"),
    license: str = typer.Option(..., "--license", help="SPDX id (e.g. Apache-2.0)"),
    out: Path = typer.Option(None, "--out", help="Output dir (default: ./<safe-name>.planula)"),
    webseed: list[str] = typer.Option(None, "--webseed", help="Webseed URL root (repeatable)"),
    base_model: str = typer.Option(None, "--base-model", help="Upstream base model id"),
    description: str = typer.Option("", "--description"),
    v2_only: bool = typer.Option(False, "--v2-only", help="Pure v2 torrent (smaller swarm)"),
    allow_restricted: bool = typer.Option(False, "--allow-restricted"),
) -> None:
    """Pack a model into a torrent + signed manifest."""
    if "/" not in name:
        err.print("[red]--name must look like org/name[/red]")
        raise typer.Exit(2)
    org, _ = name.split("/", 1)
    if license in mf.RESTRICTED_LICENSES and not allow_restricted:
        err.print(
            f"[red]{license} requires --allow-restricted and LICENSE/NOTICE files "
            "in the payload[/red]"
        )
        raise typer.Exit(2)

    content = Path(content).resolve()
    publisher = _ensure_publisher()
    sk = keys.load_signing_key()

    if out is None:
        out = Path.cwd() / f"{name.replace('/', '__')}.planula"
    out.mkdir(parents=True, exist_ok=True)

    # 1. torrent (hybrid v1+v2 by default)
    spinner = console.status(f"Hashing {content.name} ...")
    spinner.start()
    start = time.time()

    def prog(i: int) -> None:
        spinner.update(f"Hashing {content.name} ... piece {i}")

    creation = tr.create_torrent(
        content,
        model_id=name,
        webseeds=webseed,
        v2_only=v2_only,
        progress=prog,
    )
    spinner.stop()
    torrent_path = out / f"{creation.name}.torrent"
    torrent_path.write_bytes(creation.torrent_bytes)

    # 2. manifest (file paths mirror the torrent layout)
    files = mf.build_file_entries(content, torrent_name=creation.name)
    m = mf.build_manifest(
        model_id=name,
        files=files,
        license_spdx=license,
        magnet=creation.magnet,
        webseeds=webseed,
        description=description,
        base_model=base_model,
        org=org,
        publisher_pubkey_b64=publisher["public"],
    )
    mf.sign_manifest(m, sk)
    manifest_path = mf.save_manifest(m, out / "manifest.json")
    (out / "SHA256SUMS").write_text(mf.sums_text(files))
    for f in files:
        if f["execRisk"]:
            console.print(
                f"[yellow]⚠ exec-risk file in payload: {f['path']} "
                "(pickle format — loads execute code)[/yellow]"
            )

    console.print(f"[green]✓[/green] Packed [bold]{name}[/bold] "
                  f"({creation.total_size / 1e9:.2f} GB, "
                  f"{creation.piece_size >> 20} MiB pieces, "
                  f"{time.time() - start:.0f}s)")
    t = Table(show_header=False, box=None)
    t.add_row("torrent", str(torrent_path))
    t.add_row("manifest", str(manifest_path))
    t.add_row("v1 infohash", creation.info_hash_v1 or "—")
    t.add_row("v2 infohash", creation.info_hash_v2 or "—")
    t.add_row("hybrid", "yes" if (creation.info_hash_v1 and creation.info_hash_v2) else "no")
    console.print(t)
    console.print(f"[bold]magnet:[/bold] {creation.magnet}")


@app.command()
def seed(
    torrent_file: Path = typer.Argument(..., help=".torrent file to seed"),
    save_path: Path = typer.Option(Path("."), "--save-path", help="Dir containing the torrent's files"),
    port: int = typer.Option(6881, "--port", help="Listen port"),
    bind: str = typer.Option("0.0.0.0", "--bind", help="Listen interface (use 127.0.0.1 to avoid firewall prompts when testing locally)"),
    allow_private_webseeds: bool = typer.Option(
        False, "--allow-private-webseeds",
        help="Also permit loopback/private trackers and webseeds (local testing only)",
    ),
) -> None:
    """Seed an already-downloaded model. Ctrl-C to stop."""
    torrent_file = Path(torrent_file)
    if not torrent_file.exists():
        err.print(f"[red]no such file: {torrent_file}[/red]")
        raise typer.Exit(2)
    ti = tr.torrent_metadata(torrent_file)
    ses = engine.make_session(
        listen=f"{bind}:{port}", allow_private_webseeds=allow_private_webseeds
    )
    handle = engine.add_torrent(ses, torrent_file, save_path, seed_mode=True)
    console.print(
        f"[green]✓[/green] Seeding [bold]{ti['name']}[/bold] on port {port} "
        f"({ti['totalSize'] / 1e9:.2f} GB) — Ctrl-C to stop"
    )
    try:
        engine.seed_forever(ses, handle, progress=_progress_line)
    except KeyboardInterrupt:
        console.print("\n[bold]stopped.[/bold]")


@app.command()
def get(
    source: str = typer.Argument(..., help=".torrent file or magnet URI"),
    dest: Path = typer.Option(None, "--dest", help="Download dir"),
    manifest_path: Path = typer.Option(None, "--manifest", help="manifest.json to verify against"),
    peer: list[str] = typer.Option(None, "--peer", help="Direct peer host:port (repeatable)"),
    no_seed: bool = typer.Option(False, "--no-seed", help="Exit after download instead of seeding"),
    runner: str = typer.Option("hf", "--runner", help="Landing zone: hf | none"),
    accept_new_key: bool = typer.Option(False, "--accept-new-key"),
    allow_pickle: bool = typer.Option(False, "--allow-pickle"),
    timeout: float = typer.Option(1800, "--timeout", help="Seconds before giving up"),
    allow_private_webseeds: bool = typer.Option(
        False, "--allow-private-webseeds", help="Permit loopback/private webseeds (testing)"
    ),
) -> None:
    """Download a model, verify it against its signed manifest, land it, and
    keep seeding (Ctrl-C to stop)."""
    src_path = Path(source) if not source.startswith("magnet:") else None
    if src_path is not None and not src_path.exists():
        err.print(f"[red]no such file: {src_path}[/red]")
        raise typer.Exit(2)

    # locate manifest: explicit > next to the .torrent
    m = None
    if manifest_path:
        m = mf.load_manifest(manifest_path)
    elif src_path is not None and (src_path.parent / "manifest.json").exists():
        m = mf.load_manifest(src_path.parent / "manifest.json")

    if m:
        for f in m["files"]:
            if f["execRisk"] and not allow_pickle:
                err.print(
                    f"[red]refusing exec-risk file {f['path']} (pickle format loads "
                    "execute code). Use --allow-pickle to override.[/red]"
                )
                raise typer.Exit(2)

    model_id = m["modelId"] if m else (src_path.stem if src_path else "magnet-download")
    if dest is None:
        dest = DEFAULT_DOWNLOADS / model_id.replace("/", "__")
    dest.mkdir(parents=True, exist_ok=True)

    ses = engine.make_session(allow_private_webseeds=allow_private_webseeds)
    peers = _parse_peers(peer)
    handle = engine.add_torrent(ses, source, dest, peers=peers)
    if source.startswith("magnet:"):
        console.print("[dim]fetching metadata via peers/DHT...[/dim]")
        engine.wait_for_metadata(ses, handle)

    ti = handle.torrent_file()
    console.print(
        f"[bold]{ti.name()}[/bold] — {ti.size_on_disk() / 1e9:.2f} GB, "
        f"{ti.num_files()} files → {dest}"
    )
    engine.run_until_complete(ses, handle, progress=_progress_line, timeout=timeout)
    sys.stderr.write("\n")

    # verify: signatures + per-file hashes (the trust root, not the transport)
    if m:
        with console.status("Verifying signature..."):
            res = mf.verify_manifest(m, accept_new_key=accept_new_key)
        console.print(
            f"[green]✓[/green] Signed by {res['publisher']} ({res['keyId']})"
        )
        with console.status("Verifying file hashes..."):
            bad = mf.verify_directory(dest, m)
        if bad:
            for b in bad:
                err.print(f"[red]✗ {b}[/red]")
            err.print("[red]verification FAILED — files will not be installed[/red]")
            raise typer.Exit(1)
        console.print(f"[green]✓[/green] All {len(m['files'])} files verified")
    else:
        console.print("[yellow]⚠ no manifest found — downloaded without publisher verification[/yellow]")

    # landing zone
    if m and runner == "hf":
        snapshot = hf_cache.install_to_hf_cache(
            m["modelId"], m, dest, ti.name()
        )
        console.print(f"[green]✓[/green] Installed to HF cache: {snapshot}")
        ggufs = hf_cache.find_in_snapshot(snapshot, ".gguf")
        if ggufs:
            g = ggufs[0]
            console.print(f"  llama.cpp: {hf_cache.llamacpp_hint(g)}")
            console.print(f"  ollama:   create a Modelfile with FROM {g}, then `ollama create`")
            console.print(f"  lmstudio: {hf_cache.lmstudio_import_hint(g, m['modelId'])}")
        console.print(f"  load with transformers: from_pretrained({m['modelId']!r}, local_files_only=True)")

    if no_seed:
        console.print("[bold]done.[/bold] (not seeding — one-shot download)")
        return
    console.print("[bold]seeding — every download founds a reef. Ctrl-C to stop.[/bold]")
    try:
        engine.seed_forever(ses, handle, progress=_progress_line)
    except KeyboardInterrupt:
        console.print("\n[bold]stopped.[/bold]")


@app.command()
def verify(
    content_dir: Path = typer.Argument(..., help="Directory containing the downloaded files"),
    manifest_path: Path = typer.Option(..., "--manifest", help="manifest.json"),
    accept_new_key: bool = typer.Option(False, "--accept-new-key"),
) -> None:
    """Verify a download against a signed manifest (signatures + hashes)."""
    m = mf.load_manifest(manifest_path)
    res = mf.verify_manifest(m, accept_new_key=accept_new_key)
    console.print(f"[green]✓[/green] Signed by {res['publisher']} ({res['keyId']})")
    bad = mf.verify_directory(content_dir, m)
    if bad:
        for b in bad:
            err.print(f"[red]✗ {b}[/red]")
        raise typer.Exit(1)
    console.print(f"[green]✓[/green] All {len(m['files'])} files verified")


@app.command()
def info(source: Path = typer.Argument(..., help=".torrent file or manifest.json")) -> None:
    """Show torrent/manifest metadata."""
    source = Path(source)
    if source.name == "manifest.json" or source.suffix == ".json":
        m = mf.load_manifest(source)
        console.print_json(json.dumps(m, indent=2))
        return
    console.print_json(json.dumps(tr.torrent_metadata(source), indent=2))


def main() -> None:
    app()


if __name__ == "__main__":
    main()
