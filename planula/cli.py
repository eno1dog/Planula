"""Planula CLI — every download founds a reef."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from . import __version__
from . import catalog as cat
from . import daemon as dm
from . import engine, hf_cache, keys, ollama_runner, publish, webseed_server
from . import manifest as mf
from . import torrent as tr
from .web import WebUI

app = typer.Typer(
    help="Open-weight AI models, distributed by swarm. Every download founds a reef.",
    no_args_is_help=True,
    add_completion=False,
)
catalog_app = typer.Typer(help="Build and verify a model catalog (discovery; trust stays in manifests)")
app.add_typer(catalog_app, name="catalog")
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
def daemon(
    port: int = typer.Option(7337, "--port", help="Control API port"),
    bind: str = typer.Option("127.0.0.1", "--bind", help="Control API bind address"),
    listen: str = typer.Option("0.0.0.0:0", "--listen", help="BitTorrent listen interface:port"),
    allow_private_webseeds: bool = typer.Option(False, "--allow-private-webseeds", help="Testing only"),
) -> None:
    """Run a persistent transfer session (downloads survive CLI exit, DHT
    stays warm, seeding continues). Ctrl-C to stop."""
    d = dm.Daemon(listen=listen, allow_private_webseeds=allow_private_webseeds)
    try:
        d.run(host=bind, port=port)
    except KeyboardInterrupt:
        console.print("\n[bold]daemon stopped.[/bold]")


@app.command()
def status(url: str = typer.Option(None, "--url", help="Daemon URL (default $PLANULA_DAEMON)")) -> None:
    """Show what the daemon is doing."""
    if dm.ping(url) is None:
        err.print("[yellow]no daemon running "
                  f"(start one with `planula daemon`)[/yellow]")
        raise typer.Exit(1)
    st = dm.status(url)
    t = Table(title=f"planula daemon — up {st['uptime']:.0f}s, "
                   f"{st.get('dhtNodes') or 0} DHT nodes")
    t.add_column("model")
    t.add_column("progress", justify="right")
    t.add_column("peers", justify="right")
    t.add_column("↓ MB/s", justify="right")
    t.add_column("↑ MB/s", justify="right")
    t.add_column("state")
    for x in st["torrents"]:
        t.add_row(
            x["name"], f"{x['progress']*100:5.1f}%", str(x["peers"]),
            f"{x['downloadRate']/1e6:6.1f}", f"{x['uploadRate']/1e6:6.1f}",
            "seeding" if x["isSeeding"] else ("settling" if x["settled"] else x["state"]),
        )
    console.print(t)


@app.command()
def stop(
    torrent_id: str = typer.Argument(..., help="Torrent id from `planula status`"),
    url: str = typer.Option(None, "--url", help="Daemon URL"),
    remove: bool = typer.Option(False, "--remove", help="Remove from session entirely"),
) -> None:
    """Pause (and save resume data for) a daemon torrent."""
    import urllib.request
    req = urllib.request.Request(
        dm.daemon_url(url).rstrip("/") + "/stop",
        data=json.dumps({"id": torrent_id, "remove": remove}).encode(),
        headers={"Content-Type": "application/json"}, method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            json.loads(resp.read())
        console.print(f"[green]✓[/green] stopped {torrent_id[:12]}…")
    except Exception as e:  # noqa: BLE001
        err.print(f"[red]failed: {e}[/red]")
        raise typer.Exit(1)


@app.command()
def webseed(
    directory: Path = typer.Argument(..., help="Directory to serve (the torrent's parent dir)"),
    port: int = typer.Option(7338, "--port"),
    bind: str = typer.Option("127.0.0.1", "--bind", help="Use 0.0.0.0 for LAN"),
) -> None:
    """Serve a directory as a range-capable webseed (BEP 19). For testing /
    self-hosting; production webseeds belong on R2/S3/nginx/CDN."""
    directory = Path(directory).resolve()
    if not directory.is_dir():
        err.print(f"[red]not a directory: {directory}[/red]")
        raise typer.Exit(2)
    console.print(f"[green]✓[/green] webseed serving [bold]{directory}[/bold] "
                  f"on http://{bind}:{port}/ — Ctrl-C to stop")
    try:
        webseed_server.serve_forever(directory, host=bind, port=port)
    except KeyboardInterrupt:
        console.print("\n[bold]stopped.[/bold]")


@app.command()
def web(
    catalog_dir: Path = typer.Option(
        None, "--catalog",
        help="Catalog dir to serve (default: $PLANULA_CATALOG or ~/.planula/catalog)",
    ),
    port: int = typer.Option(8080, "--port"),
    bind: str = typer.Option("127.0.0.1", "--bind", help="0.0.0.0 to share on your LAN"),
    token: str = typer.Option(
        None, "--token",
        help="Require this token on POSTs (get/publish) — set it before sharing on a LAN",
    ),
    allow_private_webseeds: bool = typer.Option(
        False, "--allow-private-webseeds", help="Testing only: allow loopback webseeds"
    ),
    downloads: Path = typer.Option(
        None, "--downloads", help="Where downloads land (default: ~/.planula/downloads)"
    ),
    listen: str = typer.Option("0.0.0.0:0", "--listen", help="BitTorrent listen interface:port"),
) -> None:
    """Serve the web UI + an embedded daemon + the catalog itself.

    Others can use your node directly:
        planula get org/model --catalog http://<you>:<port>/catalog/
    """
    import os

    cat_dir = catalog_dir or os.environ.get("PLANULA_CATALOG") or (
        keys.DEFAULT_DIR / "catalog"
    )
    cat_dir = Path(cat_dir).expanduser()
    if not (cat_dir / "index.json").is_file():
        err.print(
            f"[red]no catalog at {cat_dir}[/red]\n"
            f"[cyan]hint:[/cyan] `planula catalog init {cat_dir}` then "
            f"`planula catalog add <packed-dir> --catalog {cat_dir}`"
        )
        raise typer.Exit(2)
    dl_root = downloads or DEFAULT_DOWNLOADS
    try:
        ui = WebUI(
            cat_dir,
            download_root=dl_root,
            allow_private_webseeds=allow_private_webseeds,
            token=token,
            listen=listen,
        )
    except FileNotFoundError as e:
        err.print(f"[red]{e}[/red]")
        raise typer.Exit(2)
    if token:
        console.print("[yellow]⚠ POST actions require X-Planula-Token: "
                      "<your token>[/yellow]")
    try:
        ui.run(host=bind, port=port)
    except KeyboardInterrupt:
        console.print("\n[bold]stopped.[/bold]")


# --- catalog ------------------------------------------------------------------

@catalog_app.command("init")
def catalog_init(
    directory: Path = typer.Argument(..., help="Catalog directory to create"),
) -> None:
    """Create an empty catalog (index.json, manifests/, revoked.json)."""
    cat.init(directory)
    console.print(f"[green]✓[/green] catalog initialized at {directory}")


@catalog_app.command("add")
def catalog_add(
    packed: Path = typer.Argument(..., help="Output dir of `planula pack` (contains manifest.json)"),
    catalog_dir: Path = typer.Option(..., "--catalog", help="Catalog directory"),
) -> None:
    """Add a packed model to a local catalog."""
    entry = cat.add(catalog_dir, packed)
    console.print(f"[green]✓[/green] indexed [bold]{entry['modelId']}[/bold] "
                  f"(revision {entry['revision']}, "
                  f"{entry['totalSize'] / 1e9:.2f} GB)")


@catalog_app.command("verify")
def catalog_verify(
    catalog_source: str = typer.Argument(..., help="Catalog dir or index.json URL"),
    no_webseed_check: bool = typer.Option(False, "--no-webseed-check"),
) -> None:
    """Verify every entry: signature, license, revocation, webseed floor.
    This is the CI gate for catalog PRs — exits 1 on any failure."""
    report = cat.verify(catalog_source, check_webseeds=not no_webseed_check)
    failures = 0
    for r in report:
        if r["ok"]:
            ws = ""
            if r.get("webseeds"):
                bad_ws = [w for w in r["webseeds"] if not w["ok"]]
                ws = f", {len(r['webseeds']) - len(bad_ws)}/{len(r['webseeds'])} webseeds ok"
                if bad_ws:
                    ws += f" [red]({bad_ws[0]['url']}: {bad_ws[0]['note']})[/red]"
            console.print(f"[green]✓[/green] {r['modelId']} rev {r['revision'][:8]} "
                          f"({r['files']} files, {r['totalSize'] / 1e9:.2f} GB{ws})")
        else:
            failures += 1
            err.print(f"[red]✗ {r['modelId']}: {r['error']}[/red]")
    if failures:
        err.print(f"[red]{failures} entr{'y' if failures == 1 else 'ies'} failed[/red]")
        raise typer.Exit(1)
    console.print(f"[green]✓[/green] all {len(report)} entries verified")


@catalog_app.command("revoke")
def catalog_revoke(
    key_id_value: str = typer.Argument(..., help="Publisher keyId to revoke"),
    catalog_dir: Path = typer.Option(..., "--catalog"),
    reason: str = typer.Option("revoked by catalog operator", "--reason"),
) -> None:
    """Revoke a publisher key: future get/verify of their manifests fails."""
    entry = cat.revoke(catalog_dir, key_id_value, reason)
    console.print(f"[red]revoked[/red] {entry['keyId']} — {entry['reason']}")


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
    if license in mf.RESTRICTED_LICENSES and not allow_restricted:
        err.print(
            f"[red]{license} requires --allow-restricted and LICENSE/NOTICE files "
            "in the payload[/red]"
        )
        raise typer.Exit(2)

    content = Path(content).resolve()
    _ensure_publisher()  # keygen on first run; keys are loaded inside pack_model
    if out is None:
        out = Path.cwd() / f"{name.replace('/', '__')}.planula"

    spinner = console.status(f"Hashing {content.name} ...")
    spinner.start()

    def prog(i: int) -> None:
        spinner.update(f"Hashing {content.name} ... piece {i}")

    try:
        result = publish.pack_model(
            content,
            name=name,
            license_spdx=license,
            webseeds=webseed,
            base_model=base_model,
            description=description,
            v2_only=v2_only,
            allow_restricted=allow_restricted,
            out=out,
            progress=prog,
        )
    except publish.PublishError as e:
        spinner.stop()
        err.print(f"[red]{e}[/red]")
        raise typer.Exit(2)
    spinner.stop()

    creation = result.creation
    for f in result.files:
        if f["execRisk"]:
            console.print(
                f"[yellow]⚠ exec-risk file in payload: {f['path']} "
                "(pickle format — loads execute code)[/yellow]"
            )

    console.print(f"[green]✓[/green] Packed [bold]{name}[/bold] "
                  f"({creation.total_size / 1e9:.2f} GB, "
                  f"{creation.piece_size >> 20} MiB pieces, "
                  f"{result.elapsed:.0f}s)")
    t = Table(show_header=False, box=None)
    t.add_row("torrent", str(result.torrent_path))
    t.add_row("manifest", str(result.manifest_path))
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
    source: str = typer.Argument(..., help="org/model from a catalog, a .torrent file, or a magnet URI"),
    dest: Path = typer.Option(None, "--dest", help="Download dir"),
    manifest_path: Path = typer.Option(None, "--manifest", help="manifest.json to verify against"),
    peer: list[str] = typer.Option(None, "--peer", help="Direct peer host:port (repeatable)"),
    no_seed: bool = typer.Option(False, "--no-seed", help="Exit after download instead of seeding"),
    runner: str = typer.Option(
        "hf", "--runner",
        help="Landing zone(s), comma-separated: hf | ollama | hf,ollama | none",
    ),
    accept_new_key: bool = typer.Option(False, "--accept-new-key"),
    allow_pickle: bool = typer.Option(False, "--allow-pickle"),
    timeout: float = typer.Option(1800, "--timeout", help="Seconds before giving up"),
    allow_private_webseeds: bool = typer.Option(
        False, "--allow-private-webseeds", help="Permit loopback/private webseeds (testing)"
    ),
    catalog: str = typer.Option(
        None, "--catalog",
        help="Catalog dir or index.json URL for org/model lookup "
             "(default: $PLANULA_CATALOG or ~/.planula/catalog)",
    ),
    no_daemon: bool = typer.Option(
        False, "--no-daemon", help="Run inline even if a daemon is up"
    ),
    daemon_url_opt: str = typer.Option(None, "--daemon-url", help="Daemon URL"),
) -> None:
    """Download a model, verify it against its signed manifest, land it, and
    keep seeding (in the daemon if one is running, so it survives this
    command exiting)."""
    m = None
    src_path = Path(source) if not source.startswith("magnet:") else None

    # --- resolve source -----------------------------------------------------
    if src_path is not None and src_path.exists():
        pass  # a .torrent file
    elif src_path is not None and "/" in source:
        # looks like org/model -> catalog lookup
        cat_source = catalog or os.environ.get("PLANULA_CATALOG") or str(
            keys.DEFAULT_DIR / "catalog"
        )
        try:
            m, entry, revoked = cat.resolve_manifest(cat_source, source)
            cat.check_not_revoked(m, revoked)  # early exit before any bytes move
            torrent_file = cat.resolve_torrent_file(cat_source, entry)
            if torrent_file:
                cat.verify_torrent_matches(torrent_file, m)
                source = torrent_file
                src_path = Path(torrent_file)
            else:
                source = m["magnet"]  # needs peers/DHT for metadata
                src_path = None
            console.print(f"[dim]resolved {m['modelId']} via catalog[/dim]")
        except FileNotFoundError:
            err.print(f"[red]no such file: {src_path}[/red]")
            raise typer.Exit(2)
        except cat.CatalogError as e:
            if "not in catalog" in str(e) or "no such file" in str(e):
                err.print(
                    f"[red]{e}[/red]\n[cyan]hint:[/cyan] `planula catalog add <packed-dir> "
                    f"--catalog {cat_source}` or pass a .torrent/magnet directly"
                )
            else:
                err.print(f"[red]{e}[/red]")
            raise typer.Exit(2)
    else:
        err.print(f"[red]no such file: {src_path or source}[/red]")
        raise typer.Exit(2)

    # --- locate manifest: explicit > next to the .torrent > catalog ----------
    if m is None:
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

    # --- transfer: daemon if available, else inline ---------------------------
    alive = None if no_daemon else dm.ping(daemon_url_opt)
    if alive is not None:
        console.print("[dim]using daemon (transfer survives this command; "
                      "`planula status` to watch)[/dim]")
        res = dm.add(daemon_url_opt, source, str(dest), peers=peer, seed=not no_seed)
        tid = res["id"]

        def _dp(t: dict) -> None:
            bar_len = 24
            filled = int((t["progress"] or 0) * bar_len)
            bar = "█" * filled + "░" * (bar_len - filled)
            sys.stderr.write(
                f"\r  {bar} {t['progress']*100:5.1f}%  "
                f"↓{t['downloadRate']/1e6:6.1f}MB/s ↑{t['uploadRate']/1e6:5.1f}MB/s  "
                f"peers:{t['peers']:<3}"
            )
            sys.stderr.flush()

        try:
            t = dm.wait_until_settled(daemon_url_opt, tid, timeout=timeout, progress=_dp)
        except TimeoutError as e:
            err.print(f"\n[red]{e}[/red]")
            raise typer.Exit(1)
        sys.stderr.write("\n")
        torrent_name = t["name"]
        size_gb = (t["totalWanted"] or 0) / 1e9
        console.print(f"[bold]{torrent_name}[/bold] — {size_gb:.2f} GB → {dest}")
        if no_seed:
            dm._request(dm.daemon_url(daemon_url_opt), "POST", "/stop", {"id": tid})
    else:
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
        torrent_name = ti.name()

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

    # landing zones
    runners = [r.strip() for r in runner.split(",") if r.strip()]
    bad = [r for r in runners if r not in ("hf", "ollama", "none")]
    if bad:
        err.print(f"[red]unknown --runner value(s): {', '.join(bad)}[/red]")
        raise typer.Exit(2)
    if m and "hf" in runners:
        snapshot = hf_cache.install_to_hf_cache(
            m["modelId"], m, dest, torrent_name
        )
        console.print(f"[green]✓[/green] Installed to HF cache: {snapshot}")
        ggufs = hf_cache.find_in_snapshot(snapshot, ".gguf")
        if ggufs:
            g = ggufs[0]
            console.print(f"  llama.cpp: {hf_cache.llamacpp_hint(g)}")
            console.print(f"  lmstudio: {hf_cache.lmstudio_import_hint(g, m['modelId'])}")
        console.print(f"  load with transformers: from_pretrained({m['modelId']!r}, local_files_only=True)")
        if "ollama" not in runners and ollama_runner.ollama_installed():
            console.print("  [dim]ollama:   re-run with --runner ollama to auto-import (zero-copy)[/dim]")
    if m and "ollama" in runners:
        try:
            created = ollama_runner.install_to_ollama(m, dest)
            if not created:
                console.print(
                    "[yellow]⚠ no GGUF in this pack — Ollama only imports GGUF "
                    "(safetensors packs: use --runner hf)[/yellow]"
                )
            for c in created:
                console.print(
                    f"[green]✓[/green] Ollama: [bold]{c['name']}[/bold] "
                    f"(zero-copy blob {Path(c['blob']).name[:19]}…)"
                )
                console.print(f"  try it: [cyan]ollama run {c['name']}[/cyan]")
        except ollama_runner.OllamaNotInstalled:
            console.print(
                "[yellow]⚠ ollama not found on PATH — skipping Ollama import "
                "(the download still verified and is seeding)[/yellow]"
            )
        except ollama_runner.OllamaError as e:
            err.print(f"[red]ollama import failed: {e}[/red]")
            raise typer.Exit(1)

    if alive is not None:
        if no_seed:
            console.print("[bold]done.[/bold] (paused in daemon — not seeding)")
        else:
            console.print("[bold]seeding in the daemon[/bold] — every download founds a reef. "
                          "(`planula status` to watch, `planula stop <id>` to pause)")
        return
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
