"""Planula CLI — every download founds a reef."""

from __future__ import annotations

import json
import os
import sys
import urllib.error
from datetime import UTC, datetime
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from . import (
    __version__,
    engine,
    fsutil,
    hf_cache,
    keys,
    netguard,
    ollama_runner,
    publish,
    webseed_server,
)
from . import catalog as cat
from . import checks as ck
from . import daemon as dm
from . import manifest as mf
from . import torrent as tr
from .web import DEFAULT_PORT as DEFAULT_WEB_PORT
from .web import WebError, WebUI

# Typer 0.29 advertises every boolean option as `--flag <bool>` in --help, as if
# it wanted a value. A flag has no type to display; drop it for flags and leave
# the rest of the help alone. Remove once upstream does this itself.
_typer_display_type_rich = typer.core.TyperOption.display_type_rich


def _display_type_rich(self, ctx):  # type: ignore[no-untyped-def]
    if self.is_flag:
        return None
    return _typer_display_type_rich(self, ctx)


typer.core.TyperOption.display_type_rich = _display_type_rich


def _size(n: float) -> str:
    """Bytes as a short human string, in the unit that fits.

    A 4 MB quickstart pack printed "0.00 GB", which reads as an empty download.
    """
    if n >= 1e9:
        return f"{n / 1e9:.2f} GB"
    if n >= 1e6:
        return f"{n / 1e6:.1f} MB"
    if n >= 1e3:
        return f"{n / 1e3:.1f} KB"
    return f"{n:.0f} B"


app = typer.Typer(
    help="A tool for moving open-weight models over BitTorrent. Every download founds a reef.",
    no_args_is_help=True,
    add_completion=True,
    pretty_exceptions_enable=False,
)
catalog_app = typer.Typer(
    help="Build and verify a model catalog. Discovery only: trust stays in manifests."
)
app.add_typer(catalog_app, name="catalog", rich_help_panel="Publish")
keys_app = typer.Typer(help="Your key, and the keys you have pinned. Compare them out of band.")
app.add_typer(keys_app, name="keys", rich_help_panel="Publish")
console = Console()
err = Console(stderr=True)

DEFAULT_DOWNLOADS = Path(
    os.environ.get("PLANULA_DOWNLOADS") or (keys.DEFAULT_DIR / "downloads")
).expanduser()


@app.callback(invoke_without_command=True)
def _root(
    version: bool = typer.Option(
        False, "--version", "-V", is_eager=True, help="Show the version and exit."
    ),
) -> None:
    """A tool for moving open-weight models over BitTorrent. Every download founds a reef."""
    if version:
        console.print(f"planula {__version__}")
        raise typer.Exit()


def _ensure_publisher() -> dict:
    try:
        return keys.load_publisher()
    except FileNotFoundError:
        with console.status("No publisher key found — generating one..."):
            rec = keys.keygen()
        console.print(
            f"[green]✓[/green] Generated publisher key {rec['keyId']} at {keys.KEY_FILE}",
            soft_wrap=True,  # the path is the point; do not break it mid-token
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


_PROGRESS_BUCKET = {"pct": -1}


def _progress_line(st) -> None:
    state = {
        1: "checking",
        2: "meta",
        3: "downloading",
        4: "finished",
        5: "seeding",
    }.get(int(st.state), str(st.state))
    pct = (st.progress or 0) * 100
    if not sys.stderr.isatty():
        # A carriage return in a log file or CI transcript produces one
        # mile-long line. Write a plain line per 10% step instead.
        bucket = int(pct // 10)
        if bucket == _PROGRESS_BUCKET["pct"]:
            return
        _PROGRESS_BUCKET["pct"] = bucket
        sys.stderr.write(f"  {pct:5.1f}%  {state}\n")
        sys.stderr.flush()
        return
    bar_len = 24
    filled = int((st.progress or 0) * bar_len)
    bar = "█" * filled + "░" * (bar_len - filled)
    line = (
        f"\r  {bar} {pct:5.1f}%  ↓{st.download_rate / 1e6:6.1f}MB/s "
        f"↑{st.upload_rate / 1e6:5.1f}MB/s  peers:{st.num_peers:<3} {state:<12}"
    )
    sys.stderr.write(line)
    sys.stderr.flush()


# --- commands ---------------------------------------------------------------


@app.command(rich_help_panel="Start here")
def doctor(
    json_out: bool = typer.Option(False, "--json", help="Machine-readable report"),
    interface: str = typer.Option(
        None,
        "--bind-interface",
        help="Check this interface exists, and use it for --egress.",
    ),
    egress: bool = typer.Option(
        False,
        "--egress",
        help="Contact a public IP-echo service and report the address your "
        "traffic leaves from. Off by default: it is a network call.",
    ),
) -> None:
    """Check this installation: libraries, disk, HF cache, keys, daemon, ports."""
    from planula import doctor as doc

    report = doc.run_checks(interface=interface, egress=egress)
    if json_out:
        # plain stdout, not rich's print_json: rich soft-wraps long values
        # (paths, versions), which turns `planula doctor --json | jq` into a
        # syntax error. The human path below keeps the table.
        print(report.to_json())
    else:
        t = Table(title=f"planula {__version__} — install check", title_style="bold")
        t.add_column("check")
        t.add_column("status")
        t.add_column("detail", overflow="fold")
        icon = {
            doc.OK: "[green]✓ ok[/green]",
            doc.WARN: "[yellow]⚠ warn[/yellow]",
            doc.FAIL: "[red]✗ fail[/red]",
        }
        for c in report.checks:
            detail = c.detail
            if c.hint and c.status != doc.OK:
                detail = f"{detail}\n[dim]{c.hint}[/dim]"
            t.add_row(c.title, icon[c.status], detail)
        console.print(t)
        s = report.summary
        nw, nf = s[doc.WARN], s[doc.FAIL]
        console.print(
            f"[bold]{s[doc.OK]} ok[/bold], "
            f"[yellow]{nw} warning{'s' if nw != 1 else ''}[/yellow], "
            f"[red]{nf} failure{'s' if nf != 1 else ''}[/red]"
        )
        if report.ok() and s[doc.WARN]:
            # Suggest the step that clears the warning actually present. Telling
            # someone to run `planula init` after they did is how a check loses
            # its authority.
            warned = {c.id for c in report.checks if c.status == doc.WARN}
            steps = []
            if warned & {"publisher-key", "catalog"}:
                steps.append("`planula init` creates a publisher key and a catalog")
            if "daemon" in warned:
                steps.append(
                    "`planula web` runs the UI with a daemon; `planula daemon` runs it headless"
                )
            if "ollama" in warned:
                steps.append("Ollama is optional; `planula get --runner ollama` needs it")
            if "cli" in warned:
                steps.append("add the tool's bin directory to PATH, or use `python -m planula`")
            if steps:
                console.print("[cyan]next:[/cyan]")
                for step in steps:
                    console.print(f"  · {step}", soft_wrap=True)
        if not report.ok():
            console.print("[cyan]hint:[/cyan] https://planula.dev/docs/troubleshooting/")
    if not report.ok():
        raise typer.Exit(1)


@app.command(rich_help_panel="Transfer")
def daemon(
    port: int = typer.Option(7337, "--port", help="Control API port"),
    bind: str = typer.Option("127.0.0.1", "--bind", help="Control API bind address"),
    listen: str = typer.Option("0.0.0.0:6881", "--listen", help="BitTorrent listen interface:port"),
    bind_interface: str = typer.Option(
        None,
        "--bind-interface",
        help="Pin libtorrent to this network device (a VPN tun/utun name, for "
        "example). Refuses to start if the device is missing; UPnP, NAT-PMP and "
        "LSD are off in this mode. Does not cover webseed or catalog fetches.",
    ),
    downloads: Path = typer.Option(
        None,
        "--downloads",
        help="Only directory the control API may write into (default: $PLANULA_DOWNLOADS "
        "or ~/.planula/downloads)",
    ),
    allow_private_webseeds: bool = typer.Option(
        False,
        "--allow-private-webseeds",
        help="Permit loopback/private webseeds and trackers. Needed for a LAN "
        "mirror; it turns off the outbound SSRF filter for this session.",
    ),
    no_dht: bool = typer.Option(
        False, "--no-dht", help="Do not join the DHT (direct peers and trackers only)"
    ),
    no_upnp: bool = typer.Option(
        False,
        "--no-upnp",
        help="Do not ask the router to forward the BitTorrent port (UPnP/NAT-PMP). "
        "It is on by default, which changes state on the router for the life of the process.",
    ),
    no_token: bool = typer.Option(
        False,
        "--no-token",
        help="Do not require the control token on loopback (loopback development only; "
        "an off-loopback --bind always requires one).",
    ),
) -> None:
    """Run a persistent transfer session (downloads survive CLI exit, DHT
    stays warm, seeding continues). Ctrl-C to stop."""
    try:
        d = dm.Daemon(
            listen=listen,
            allow_private_webseeds=allow_private_webseeds,
            interface=bind_interface,
            download_root=downloads,
            no_token=no_token,
            dht=not no_dht,
            upnp=not no_upnp,
        )
        d.run(host=bind, port=port)
    except dm.DaemonError as e:
        # --no-token off loopback, or an unwritable download root: a refusal,
        # not a crash. A traceback here reads like a bug in the user's command.
        err.print(f"[red]{e}[/red]")
        raise typer.Exit(2) from e
    except KeyboardInterrupt:
        console.print("\n[bold]daemon stopped.[/bold]")


@app.command(rich_help_panel="Transfer")
def status(
    url: str = typer.Option(
        None, "--url", "--daemon-url", help="Daemon URL (default $PLANULA_DAEMON)"
    ),
    json_out: bool = typer.Option(False, "--json", help="Print the daemon's JSON as-is"),
) -> None:
    """Show what the daemon is doing."""
    if dm.ping(url) is None:
        err.print("[yellow]no daemon running (start one with `planula daemon`)[/yellow]")
        raise typer.Exit(1)
    st = dm.status(url)
    if json_out:
        console.print_json(json.dumps(st))
        return
    if not st["torrents"]:
        console.print(
            f"[dim]daemon up {st['uptime']:.0f}s, {st.get('dhtNodes') or 0} DHT nodes "
            "— nothing in flight[/dim]"
        )
        return
    t = Table(title=f"planula daemon — up {st['uptime']:.0f}s, {st.get('dhtNodes') or 0} DHT nodes")
    t.add_column("id", style="dim")
    t.add_column("model")
    t.add_column("progress", justify="right")
    t.add_column("peers", justify="right")
    t.add_column("↓ MB/s", justify="right")
    t.add_column("↑ MB/s", justify="right")
    t.add_column("state")
    for x in st["torrents"]:
        t.add_row(
            str(x["id"])[:12],
            x["name"],
            f"{x['progress'] * 100:5.1f}%",
            str(x["peers"]),
            f"{x['downloadRate'] / 1e6:6.1f}",
            f"{x['uploadRate'] / 1e6:6.1f}",
            "seeding" if x["isSeeding"] else ("settling" if x["settled"] else x["state"]),
        )
    console.print(t)


@app.command(rich_help_panel="Transfer")
def stop(
    torrent_id: str = typer.Argument(..., help="Torrent id from `planula status`"),
    url: str = typer.Option(None, "--url", "--daemon-url", help="Daemon URL"),
    remove: bool = typer.Option(False, "--remove", help="Remove from session entirely"),
) -> None:
    """Pause (and save resume data for) a daemon torrent."""
    try:
        dm._request(dm.daemon_url(url), "POST", "/stop", {"id": torrent_id, "remove": remove})
        console.print(f"[green]✓[/green] stopped {torrent_id[:12]}…")
    except Exception as e:  # noqa: BLE001
        err.print(f"[red]failed: {e}[/red]\n[cyan]hint:[/cyan] `planula status` lists live ids")
        raise typer.Exit(1) from e


@app.command(rich_help_panel="Publish")
def webseed(
    directory: Path = typer.Argument(..., help="Directory to serve (the torrent's parent dir)"),
    port: int = typer.Option(7338, "--port"),
    bind: str = typer.Option("127.0.0.1", "--bind", help="Use 0.0.0.0 for LAN"),
) -> None:
    """Serve a directory as a range-capable webseed (BEP 19).

    For testing and self-hosting; production webseeds belong on R2/S3/nginx/CDN.
    """
    directory = Path(directory).resolve()
    if not directory.is_dir():
        err.print(f"[red]not a directory: {directory}[/red]")
        raise typer.Exit(2)
    console.print(
        f"[green]✓[/green] webseed serving [bold]{directory}[/bold] "
        f"on http://{bind}:{port}/ — Ctrl-C to stop"
    )
    try:
        webseed_server.serve_forever(directory, host=bind, port=port)
    except KeyboardInterrupt:
        console.print("\n[bold]stopped.[/bold]")


@app.command(rich_help_panel="Serve")
def web(
    catalog_dir: Path = typer.Option(
        None,
        "--catalog",
        help="Catalog dir to serve (default: $PLANULA_CATALOG or ~/.planula/catalog)",
    ),
    port: int = typer.Option(
        DEFAULT_WEB_PORT,
        "--port",
        help="Web UI port. Not 8080: qBittorrent's Web UI defaults there too.",
    ),
    bind: str = typer.Option("127.0.0.1", "--bind", help="0.0.0.0 to share on your LAN"),
    token: str = typer.Option(
        None,
        "--token",
        envvar="PLANULA_TOKEN",
        help="Require this token on writes instead of the generated one "
        "(default: a per-node token in $PLANULA_HOME/web.token)",
    ),
    no_token: bool = typer.Option(
        False,
        "--no-token",
        help="Disable write authentication. Loopback development only — anyone who can "
        "reach the port can then publish files from this machine and start downloads.",
    ),
    allow_private_webseeds: bool = typer.Option(
        False,
        "--allow-private-webseeds",
        help="Permit loopback/private webseeds. Needed for a LAN mirror; it turns "
        "off the outbound SSRF filter for this session.",
    ),
    no_dht: bool = typer.Option(
        False, "--no-dht", help="Do not join the DHT (direct peers and trackers only)"
    ),
    no_upnp: bool = typer.Option(
        False,
        "--no-upnp",
        help="Do not ask the router to forward the BitTorrent port (UPnP/NAT-PMP). "
        "It is on by default, which changes state on the router for the life of the process.",
    ),
    downloads: Path = typer.Option(
        None,
        "--downloads",
        help="Where downloads land (default: $PLANULA_DOWNLOADS or ~/.planula/downloads)",
    ),
    listen: str = typer.Option("0.0.0.0:6881", "--listen", help="BitTorrent listen interface:port"),
    bind_interface: str = typer.Option(
        None,
        "--bind-interface",
        help="Pin libtorrent to this network device (a VPN tun/utun name, for "
        "example). Refuses to start if the device is missing; UPnP, NAT-PMP and "
        "LSD are off in this mode. Does not cover webseed or catalog fetches.",
    ),
) -> None:
    """Serve the web UI + an embedded daemon + the catalog itself.

    Others can use your node directly:
        planula get org/model --catalog http://<you>:<port>/catalog/
    """
    import os

    cat_dir = catalog_dir or os.environ.get("PLANULA_CATALOG") or (keys.DEFAULT_DIR / "catalog")
    cat_dir = Path(cat_dir).expanduser()
    if not (cat_dir / "index.json").is_file():
        # The default location is what `planula init` creates, so the command in
        # the hint should be the one a user can type without arguments.
        init_cmd = (
            "planula init" if cat_dir == keys.DEFAULT_DIR / "catalog" else f"planula init {cat_dir}"
        )
        err.print(
            f"[red]no catalog at {cat_dir}[/red]\n"
            f"[cyan]hint:[/cyan] `{init_cmd}` creates a publisher key and an empty "
            "catalog; `planula catalog add <packed-dir>` indexes a model into it",
            soft_wrap=True,
        )
        raise typer.Exit(2)
    dl_root = downloads or DEFAULT_DOWNLOADS
    if no_token and token:
        err.print("[red]--token and --no-token contradict each other[/red]")
        raise typer.Exit(2)
    try:
        ui = WebUI(
            cat_dir,
            download_root=dl_root,
            allow_private_webseeds=allow_private_webseeds,
            token=token,
            no_token=no_token,
            listen=listen,
            dht=not no_dht,
            upnp=not no_upnp,
            interface=bind_interface,
        )
    except (FileNotFoundError, WebError) as e:
        err.print(f"[red]{e}[/red]")
        raise typer.Exit(2) from e
    try:
        ui.run(host=bind, port=port)
    except WebError as e:
        # A refusal (e.g. --no-token on a reachable bind) is a two-line error,
        # not a traceback that reads like a bug in the user's command.
        err.print(f"[red]{e}[/red]")
        raise typer.Exit(2) from e
    except KeyboardInterrupt:
        console.print("\n[bold]stopped.[/bold]")


# --- verification & community -------------------------------------------------


@app.command(rich_help_panel="Inspect")
def verify(
    target: str = typer.Argument(
        ...,
        help="org/model from a catalog, a packed/downloaded dir, or hf://org/model@rev",
    ),
    catalog_opt: str = typer.Option(
        None,
        "--catalog",
        help="Catalog dir or index.json URL (default: $PLANULA_CATALOG or ~/.planula/catalog)",
    ),
    manifest_path: Path = typer.Option(
        None,
        "--manifest",
        help="manifest.json for a content dir or hf:// target (when not in a catalog)",
    ),
    content_dir: Path = typer.Option(
        None, "--content", help="Content dir for deep checks (default: infer)"
    ),
    json_out: bool = typer.Option(False, "--json", help="Machine-readable report"),
    no_webseed_check: bool = typer.Option(
        False, "--no-webseed-check", help="Skip the webseed HTTP Range probe"
    ),
    no_upstream_check: bool = typer.Option(
        False,
        "--no-upstream-check",
        help="Skip the check of a signed upstream revision against Hugging Face.",
    ),
    allow_private_webseeds: bool = typer.Option(
        False,
        "--allow-private-webseeds",
        help="Let the webseed probe reach loopback/private addresses (a LAN mirror).",
    ),
    accept_new_key: bool = typer.Option(
        False,
        "--accept-new-key",
        help="Accept a publisher key that differs from the pinned one (rotation). "
        "First contact is always pinned automatically.",
    ),
    no_pin: bool = typer.Option(
        False,
        "--no-pin",
        help="Do not read or write the pin store (signature + expiry only). "
        "A valid signature by a different key then passes; for audit hosts.",
    ),
) -> None:
    """Run every check on a model: signature, license, paths, formats, webseeds.

    Deep checks run wherever the bytes are: a pack directory, a download, a
    local directory with --manifest, or a cached Hugging Face snapshot named by
    hf://org/model@rev. No peer or catalog is required for the local forms.
    """
    import os

    from planula import checks as ck
    from planula import content as ct
    from planula import verify as vf

    cat_source = (
        catalog_opt or os.environ.get("PLANULA_CATALOG") or str(keys.DEFAULT_DIR / "catalog")
    )
    tpath = Path(target).expanduser()
    resolved: vf.ResolvedTarget | None = None
    endorsement_content: Path | None = None

    try:
        if target.startswith("hf://"):
            resolved = vf.resolve_hf_target(
                target, manifest_path=manifest_path, catalog_source=cat_source
            )
        elif tpath.exists():
            resolved = vf.resolve_local_target(
                tpath, manifest_path=manifest_path, content_dir=content_dir
            )
        elif "/" in target and not target.startswith((".", "/")):
            try:
                m, entry, revoked = cat.resolve_manifest(cat_source, target)
                cat.check_not_revoked(m, revoked)
                catalog_torrent = cat.resolve_torrent_file(cat_source, entry)
                guess = DEFAULT_DOWNLOADS / target.replace("/", "__")
                layout = None
                if content_dir is not None:
                    cdir = Path(content_dir).expanduser()
                    if not cdir.is_dir():
                        err.print(f"[red]--content {content_dir} is not a directory[/red]")
                        raise typer.Exit(2)
                    layout = ct.local_layout_for_manifest(cdir, m)
                    endorsement_content = cdir
                elif guess.is_dir():
                    # files land as <dest>/<torrent-name>/..., so the content
                    # root is the download dir itself
                    layout = ct.local_layout_for_manifest(guess, m)
                    endorsement_content = guess
                resolved = vf.ResolvedTarget(
                    manifest=m,
                    content=layout,
                    torrent_file=catalog_torrent,
                    catalog_model_id=target,
                )
            except cat.CatalogError as e:
                err.print(f"[red]{e}[/red]")
                raise typer.Exit(2) from e
            except ct.ContentError as e:
                err.print(f"[red]{e}[/red]")
                raise typer.Exit(2) from e
            except netguard.FetchError as e:
                err.print(f"[red]catalog did not answer: {e.url or cat_source}[/red]")
                raise typer.Exit(2) from e
        else:
            err.print(f"[red]no such target: {target}[/red]")
            raise typer.Exit(2)
    except vf.VerifyError as e:
        err.print(f"[red]{e}[/red]")
        raise typer.Exit(2) from e

    assert resolved is not None
    m = resolved.manifest
    report = ck.run_checks(
        m,
        content_layout=resolved.content,
        torrent_file=resolved.torrent_file,
        check_webseeds=not no_webseed_check,
        check_upstream=not no_upstream_check,
        allow_private_webseeds=allow_private_webseeds,
        # verification of content that will be trusted runs the TOFU pin check:
        # a valid signature by an unknown-but-different key is the attack this
        # catches. --accept-new-key is the user's explicit rotation approval.
        tofu=not no_pin,
        accept_new_key=accept_new_key,
    )

    if json_out:
        # same reason as `doctor --json`: rich would soft-wrap long details
        print(json.dumps(report.as_dict(), indent=2))
    else:
        if resolved.snapshot is not None:
            console.print(f"[dim]snapshot {resolved.snapshot}[/dim]", soft_wrap=True)
        t = Table(
            title=f"verification — {m['modelId']} rev {m['revision'][:8]}", title_style="bold"
        )
        t.add_column("check")
        t.add_column("status")
        t.add_column("detail", overflow="fold")
        icon = {
            ck.PASS: "[green]✓ pass[/green]",
            ck.WARN: "[yellow]⚠ warn[/yellow]",
            ck.FAIL: "[red]✗ fail[/red]",
            ck.SKIP: "[dim]– skip[/dim]",
        }
        for c in report.checks:
            t.add_row(c.title, icon[c.status], c.detail)
        console.print(t)
        s = report.summary
        console.print(
            f"[bold]{s.get('pass', 0)} passed[/bold], "
            f"[yellow]{s.get('warn', 0)} warned[/yellow], "
            f"[red]{s.get('fail', 0)} failed[/red], "
            f"[dim]{s.get('skip', 0)} skipped[/dim]"
        )

    # endorsements (when resolved via a catalog)
    if resolved.catalog_model_id:
        try:
            from planula import endorse as en

            count, valid, problems = en.count_endorsements(
                m, cat_source, content_dir=endorsement_content
            )
            if count:
                orgs = ", ".join(sorted({e.get("org", "?") for e in valid}))
                console.print(f"[green]◈[/green] endorsed by {count} community verifier(s): {orgs}")
            for p in problems[:3]:
                console.print(f"  [dim]· {p}[/dim]")
        except Exception:  # noqa: BLE001 — endorsements are advisory
            pass

    if not report.ok():
        raise typer.Exit(1)


@app.command(rich_help_panel="Publish")
def endorse(
    target: str = typer.Argument(..., help="org/model from a catalog"),
    catalog_opt: str = typer.Option(
        None,
        "--catalog",
        help="Catalog dir to vouch into (default: $PLANULA_CATALOG or ~/.planula/catalog)",
    ),
    content_dir: Path = typer.Option(
        None,
        "--content",
        help="Your verified download dir — enables deep checks (you vouch "
        "for bytes you actually ran)",
    ),
    org: str = typer.Option("community", "--org", help="Your org/community name"),
    note: str = typer.Option("", "--note", help="e.g. 'ran on M3 Max, outputs sane'"),
    no_webseed_check: bool = typer.Option(
        False, "--no-webseed-check", help="Skip the webseed HTTP Range probe"
    ),
) -> None:
    """Vouch for a model with your key, after the checks pass.

    Deep checks run against --content, or this node's verified download. The
    signed verdict is written to the catalog's endorsement store; contributing
    one to a shared catalog means opening a PR with the new file.
    """
    import os

    from planula import endorse as en

    cat_source = (
        catalog_opt or os.environ.get("PLANULA_CATALOG") or str(keys.DEFAULT_DIR / "catalog")
    )
    content = content_dir
    if content is None:
        guess = DEFAULT_DOWNLOADS / target.replace("/", "__")
        if guess.is_dir():
            content = guess
            console.print(f"[dim]using local download {guess} for deep checks[/dim]")
    if cat._is_url(cat_source):
        err.print(
            f"[red]cannot endorse into a remote catalog: {cat_source}[/red]\n"
            "[cyan]hint:[/cyan] clone the catalog, `planula endorse` against the local "
            "copy (it writes endorsements/), then open a PR"
        )
        raise typer.Exit(2)
    try:
        endorsement, report = en.endorse(
            target,
            cat_source,
            content_dir=content,
            org=org,
            note=note,
            check_webseeds=not no_webseed_check,
        )
    except (en.EndorsementError, cat.CatalogError) as e:
        err.print(f"[red]{e}[/red]")
        raise typer.Exit(1) from e
    s = report.summary
    console.print(
        f"[green]✓[/green] endorsed [bold]{endorsement['modelId']}[/bold] "
        f"rev {endorsement['revision'][:8]} "
        f"({s.get('pass', 0)} checks passed) as [bold]{org}[/bold]"
    )
    if not cat._is_url(cat_source):
        console.print(
            f"  stored: {Path(cat_source) / 'endorsements'} "
            f"(PR it to a shared catalog to count for others)"
        )
    console.print(f"  key: {endorsement['keyId']}")


# --- catalog ------------------------------------------------------------------


@catalog_app.command("init")
def catalog_init(
    directory: Path = typer.Argument(None, help="Catalog directory to create"),
) -> None:
    """Create an empty catalog (index.json, manifests/, revoked.json)."""
    directory = directory or Path(
        os.environ.get("PLANULA_CATALOG") or (keys.DEFAULT_DIR / "catalog")
    )
    if cat._is_url(str(directory)):
        err.print("[red]a catalog you can write to must be a local directory[/red]")
        raise typer.Exit(2)
    cat.init(directory)
    console.print(f"[green]✓[/green] catalog initialized at {directory}")
    console.print(f"  [dim]hint: export PLANULA_CATALOG={directory}[/dim]")


@catalog_app.command("add")
def catalog_add(
    packed: Path = typer.Argument(
        ..., help="Output dir of `planula pack` (contains manifest.json)"
    ),
    catalog_dir: Path = typer.Option(
        None,
        "--catalog",
        envvar="PLANULA_CATALOG",
        help="Catalog directory (default: $PLANULA_CATALOG or ~/.planula/catalog)",
    ),
    replace: bool = typer.Option(
        False, "--replace", help="Replace an existing entry that holds a different revision"
    ),
) -> None:
    """Add a packed model to a local catalog."""
    catalog_dir = catalog_dir or (keys.DEFAULT_DIR / "catalog")
    try:
        entry = cat.add(catalog_dir, packed, replace=replace)
    except cat.CatalogError as e:
        err.print(f"[red]{e}[/red]")
        raise typer.Exit(2) from e
    console.print(
        f"[green]✓[/green] indexed [bold]{entry['modelId']}[/bold] "
        f"(revision {entry['revision']}, "
        f"{_size(entry['totalSize'])})"
    )
    report_path = packed / "verification.json"
    if report_path.is_file():
        try:
            summary = fsutil.loads_json(report_path.read_text()).get("summary", {})
        except ValueError:
            summary = {}
        if summary.get("fail"):
            err.print(
                f"[yellow]⚠ the pack's own report has {summary['fail']} failure(s); "
                "it is indexed, and clients will see that report[/yellow]"
            )
        elif summary:
            console.print(
                f"  checks: {summary.get('pass', 0)} pass, {summary.get('warn', 0)} warn, "
                f"{summary.get('skip', 0)} skip"
            )


@catalog_app.command("verify")
def catalog_verify(
    catalog_source: str = typer.Argument(None, help="Catalog dir or index.json URL"),
    no_webseed_check: bool = typer.Option(
        False, "--no-webseed-check", help="Skip the webseed HTTP Range probe"
    ),
    no_upstream_check: bool = typer.Option(
        False,
        "--no-upstream-check",
        help="Skip the check of a signed upstream revision against Hugging Face.",
    ),
    allow_private_webseeds: bool = typer.Option(
        False,
        "--allow-private-webseeds",
        help="Permit loopback/private webseeds (a LAN mirror).",
    ),
) -> None:
    """Verify every entry: signature, license, revocation, webseed floor.
    This is the CI gate for catalog PRs — exits 1 on any failure."""
    catalog_source = catalog_source or (
        os.environ.get("PLANULA_CATALOG") or str(keys.DEFAULT_DIR / "catalog")
    )
    report = cat.verify(
        catalog_source,
        check_webseeds=not no_webseed_check,
        check_upstream=not no_upstream_check,
        allow_private_webseeds=allow_private_webseeds,
    )
    failures = 0
    for r in report:
        if r["ok"]:
            c = r.get("checks") or {}
            ws = ""
            if r.get("webseeds"):
                bad_ws = [w for w in r["webseeds"] if not w["ok"]]
                ws = f", {len(r['webseeds']) - len(bad_ws)}/{len(r['webseeds'])} webseeds ok"
            endorsers = r.get("endorsements") or 0
            endorse_s = (
                f", [cyan]◈{endorsers}[/cyan] endorsement" + ("s" if endorsers != 1 else "")
                if endorsers
                else ""
            )
            console.print(
                f"[green]✓[/green] {r['modelId']} rev {r['revision'][:8]} "
                f"({r['files']} files, {_size(r['totalSize'])}{ws})"
                f" [dim]checks: {c.get('pass', 0)}✓/"
                f"{c.get('warn', 0)}⚠/{c.get('fail', 0)}✗[/dim]{endorse_s}"
            )
        else:
            failures += 1
            err.print(f"[red]✗ {r['modelId']}: {r['error']}[/red]")
    if failures:
        err.print(f"[red]{failures} entr{'y' if failures == 1 else 'ies'} failed[/red]")
        raise typer.Exit(1)
    console.print(f"[green]✓[/green] all {len(report)} entries verified")


@catalog_app.command("list")
def catalog_list(
    catalog_source: str = typer.Argument(None, help="Catalog dir or index.json URL"),
    catalog_dir: str = typer.Option(
        None, "--catalog", help="Catalog dir or index.json URL (same as the argument)"
    ),
    json_out: bool = typer.Option(False, "--json", help="Print the index as JSON"),
) -> None:
    """List the models in a catalog: id, revision, licence, size, publisher."""
    catalog_source = (
        catalog_dir
        or catalog_source
        or (os.environ.get("PLANULA_CATALOG") or str(keys.DEFAULT_DIR / "catalog"))
    )
    try:
        index = cat.load_index(catalog_source)
        revoked = cat.load_revoked(catalog_source)
    except (cat.CatalogError, OSError) as e:
        if "no such file" in str(e):
            err.print(
                f"[red]no catalog at {catalog_source}[/red]\n"
                "[cyan]hint:[/cyan] `planula init` creates one; `--catalog URL` reads a "
                "catalog someone else serves"
            )
            raise typer.Exit(2) from None
        err.print(f"[red]{e}[/red]")
        raise typer.Exit(1) from e

    models = index.get("models") or []
    if json_out:
        console.print_json(json.dumps(index))
        return
    if not models:
        console.print(f"[dim]{catalog_source} — no models yet[/dim]")
        console.print("  planula catalog add <packed-dir>  indexes a model")
        return

    table = Table(box=None, pad_edge=False, header_style="dim")
    table.add_column("model")
    table.add_column("revision", style="dim")
    table.add_column("license")
    table.add_column("size", justify="right")
    table.add_column("publisher")
    for e in models:
        model_id = str(e.get("modelId") or "?")
        rev = str(e.get("revision") or "")
        revoked_here = cat.is_revoked(str(e.get("keyId") or ""), revoked)
        if revoked_here:
            model_id = f"[red]{model_id}[/red]"
            rev = f"[red]{rev[:8]} revoked[/red]"
        else:
            rev = rev[:8]
        size = _size(e.get("totalSize") or 0)
        table.add_row(
            model_id, rev, str(e.get("license") or "?"), size, str(e.get("publisher") or "?")
        )
    console.print(table)
    n = len(models)
    console.print(f"[dim]{n} model{'s' if n != 1 else ''} in {catalog_source}[/dim]")


@catalog_app.command("revoke")
def catalog_revoke(
    key_id_value: str = typer.Argument(..., help="Publisher keyId to revoke"),
    catalog_dir: Path = typer.Option(
        None,
        "--catalog",
        envvar="PLANULA_CATALOG",
        help="Catalog directory (default: $PLANULA_CATALOG or ~/.planula/catalog)",
    ),
    reason: str = typer.Option("revoked by catalog operator", "--reason"),
) -> None:
    """Revoke a publisher key: future get/verify of their manifests fails."""
    entry = cat.revoke(catalog_dir or (keys.DEFAULT_DIR / "catalog"), key_id_value, reason)
    console.print(f"[red]revoked[/red] {entry['keyId']} — {entry['reason']}")


@app.command(rich_help_panel="Start here")
def init(
    directory: Path = typer.Argument(
        None, help="Catalog to create (default: $PLANULA_CATALOG or ~/.planula/catalog)"
    ),
    no_key: bool = typer.Option(False, "--no-key", help="Do not create a publisher key"),
) -> None:
    """First-run setup: a publisher key and a local catalog.

    Idempotent — an existing key or catalog is left as it is, so running this
    twice is harmless. `planula web` needs the catalog; publishing needs the
    key; downloading needs neither.
    """
    directory = (
        Path(directory).expanduser()
        if directory
        else Path(os.environ.get("PLANULA_CATALOG") or (keys.DEFAULT_DIR / "catalog"))
    )
    if cat._is_url(str(directory)):
        err.print("[red]a catalog you write to must be a local directory[/red]")
        raise typer.Exit(2)

    if keys.KEY_FILE.exists():
        console.print(
            f"[green]✓[/green] publisher key already present: {keys.load_publisher()['keyId']}"
        )
    elif no_key:
        console.print("[dim]publisher key: skipped (--no-key)[/dim]")
    else:
        try:
            rec = keys.keygen()
        except FileExistsError:  # another process won the O_EXCL race
            rec = keys.load_publisher()
        console.print(f"[green]✓[/green] publisher key: {rec['keyId']}")
        # soft_wrap: a path broken across lines cannot be copied out of the terminal.
        console.print(
            f"  [dim]private: {keys.KEY_FILE} (back this up, keep it secret)[/dim]",
            soft_wrap=True,
        )

    try:
        cat.init(directory)
    except (cat.CatalogError, OSError) as e:
        err.print(f"[red]cannot create the catalog at {directory}: {e}[/red]")
        raise typer.Exit(2) from e
    console.print(f"[green]✓[/green] catalog at {directory}", soft_wrap=True)

    default_catalog = Path(os.environ.get("PLANULA_CATALOG") or (keys.DEFAULT_DIR / "catalog"))
    web_hint = (
        "planula web" if directory == default_catalog else f"planula web --catalog {directory}"
    )
    console.print("\nnext:")
    console.print(f"  [cyan]{web_hint}[/cyan]  # the UI, catalog and a daemon", soft_wrap=True)
    console.print(
        "  [cyan]planula pack DIR --name org/model --license Apache-2.0[/cyan]  # publish",
        soft_wrap=True,
    )
    console.print(
        "  [cyan]planula get org/model --catalog URL[/cyan]                # download",
        soft_wrap=True,
    )


@app.command(rich_help_panel="Publish")
def keygen() -> None:
    """Generate a publisher ed25519 keypair (~/.planula/keys/publisher.json)."""
    if keys.KEY_FILE.exists():
        err.print(f"[yellow]publisher key already exists: {keys.KEY_FILE}[/yellow]")
        raise typer.Exit(1)
    rec = keys.keygen()
    console.print(f"[green]✓[/green] Publisher key: {rec['keyId']}")
    console.print(f"  private: {keys.KEY_FILE} (keep secret)", soft_wrap=True)


@keys_app.command("fingerprint")
def keys_fingerprint(
    org: str = typer.Option(None, "--org", help="Print the pinned key for this org"),
    all_pins: bool = typer.Option(False, "--all", help="Every pinned org"),
) -> None:
    """A 24-digit number you can read aloud to check a key.

    First contact is unauthenticated: whatever key the catalog served is the
    key that gets pinned. This is the number to compare over a different
    channel — a call, a signed release note, the publisher's site — before you
    trust a download.
    """
    if org:
        raw = keys.get_pinned(org)
        if raw is None:
            err.print(f"[red]no pin for {org!r}[/red]")
            raise typer.Exit(1)
        console.print(f"{org}: [bold]{keys.safety_number(raw)}[/bold]")
        console.print(f"  {keys.key_id(raw)}", soft_wrap=True)
        return

    if all_pins or not keys.KEY_FILE.exists():
        pins = keys.load_pins()
        if not pins:
            console.print("no publishers pinned yet")
            return
        table = Table(show_header=True, box=None)
        table.add_column("org")
        table.add_column("safety number")
        table.add_column("pinned")
        for name, entry in sorted(pins.items()):
            pub = entry.get("pubkey") if isinstance(entry, dict) else None
            if not isinstance(pub, str):
                table.add_row(name, "corrupt entry", "—")
                continue
            table.add_row(name, keys.safety_number(pub), _age(entry.get("pinnedAt")))
        console.print(table)
        return

    rec = keys.load_publisher()
    console.print(f"publisher [bold]{rec['keyId']}[/bold]")
    console.print(f"[bold]{keys.safety_number(rec['public'])}[/bold]", soft_wrap=True)
    console.print("  read this to someone over a different channel to confirm it")


def _parse_expires(value: str) -> tuple[str | None, int | None]:
    """Parse `--expires`: `<N>d` days from packing, or an ISO-8601 timestamp."""
    text = (value or "").strip()
    if text.endswith("d") and text[:-1].isascii() and text[:-1].isdigit():
        days = int(text[:-1])
        if days < 1:
            raise ValueError("--expires days must be at least 1")
        return None, days
    if not text:
        raise ValueError("--expires needs <N>d or an ISO-8601 timestamp")
    return text, None


def _age(stamp: object) -> str:
    """Human age of a pin, because a two-year-old TOFU decision is a decision
    nobody re-made."""
    if not isinstance(stamp, str):
        return "unknown"
    try:
        then = datetime.fromisoformat(stamp)
    except ValueError:
        return "unknown"
    days = (datetime.now(UTC) - then).days
    if days < 1:
        return "today"
    if days < 60:
        return f"{days} days ago"
    if days < 730:
        return f"{days // 30} months ago"
    return f"{days // 365} years ago"


@app.command(rich_help_panel="Publish")
def pack(
    content: Path = typer.Argument(..., help="Model directory or single file (e.g. a .gguf)"),
    name: str = typer.Option(..., "--name", help="Model id, org/name (e.g. qwen/qwen3-8b-gguf)"),
    license: str = typer.Option(..., "--license", help="SPDX id (e.g. Apache-2.0)"),
    out: Path = typer.Option(None, "--out", help="Output dir (default: ./<safe-name>.planula)"),
    webseed: list[str] = typer.Option(None, "--webseed", help="Webseed URL root (repeatable)"),
    base_model: str = typer.Option(None, "--base-model", help="Upstream base model id"),
    upstream: str = typer.Option(
        None,
        "--upstream",
        help="Pin the source revision: org/name@<40-hex commit>. Detected "
        "automatically when the payload is inside a Hugging Face cache snapshot.",
    ),
    description: str = typer.Option("", "--description"),
    version: int = typer.Option(
        1,
        "--version",
        help="Release sequence number for this model id. Bump it on every release; "
        "clients remember the highest one they have seen and refuse a rollback.",
    ),
    expires: str = typer.Option(
        "90d",
        "--expires",
        help="Freshness lifetime: <N>d days from pack time, or an ISO-8601 UTC "
        "timestamp with timezone. Verification fails once it passes.",
    ),
    v2_only: bool = typer.Option(False, "--v2-only", help="Pure v2 torrent (smaller swarm)"),
    allow_restricted: bool = typer.Option(
        False,
        "--allow-restricted",
        help="Pack a redistribution-restricted licence (Llama, Gemma, Qwen). "
        "Requires the upstream LICENSE and NOTICE in the payload.",
    ),
    allow_check_failures: bool = typer.Option(
        False,
        "--allow-check-failures",
        help="Exit 0 even when the pack's own check report has failures (debugging only).",
    ),
) -> None:
    """Pack a model into a torrent + signed manifest."""
    if "/" not in name:
        err.print("[red]--name must look like org/name[/red]")
        raise typer.Exit(2)
    if version < 1:
        err.print("[red]--version must be a positive integer[/red]")
        raise typer.Exit(2)
    try:
        expires_at, expires_days = _parse_expires(expires)
    except ValueError as e:
        err.print(f"[red]{e}[/red]")
        raise typer.Exit(2) from e
    if license in mf.RESTRICTED_LICENSES and not allow_restricted:
        err.print(
            f"[red]{license} requires --allow-restricted and LICENSE/NOTICE files "
            "in the payload[/red]"
        )
        raise typer.Exit(2)

    upstream_ref = None
    if upstream:
        repo, _, commit = upstream.partition("@")
        if "/" not in repo or len(commit) != 40 or not all(c in "0123456789abcdef" for c in commit):
            err.print("[red]--upstream must look like org/name@<40-hex commit>[/red]")
            raise typer.Exit(2)
        upstream_ref = {"repoId": repo, "commit": commit, "path": ""}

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
            upstream=upstream_ref,
            version=version,
            expires=expires_at,
            freshness_days=expires_days,
            progress=prog,
        )
    except publish.PublishError as e:
        spinner.stop()
        err.print(f"[red]{e}[/red]")
        raise typer.Exit(2) from e
    spinner.stop()

    creation = result.creation
    for f in result.files:
        if f["execRisk"]:
            console.print(
                f"[yellow]⚠ exec-risk file in payload: {f['path']} "
                "(pickle format — loads execute code)[/yellow]"
            )

    console.print(
        f"[green]✓[/green] Packed [bold]{name}[/bold] "
        f"({_size(creation.total_size)}, "
        f"{creation.piece_size >> 20} MiB pieces, "
        f"{result.elapsed:.0f}s)"
    )
    t = Table(show_header=False, box=None)
    t.add_row("torrent", str(result.torrent_path))
    t.add_row("manifest", str(result.manifest_path))
    t.add_row("v1 infohash", creation.info_hash_v1 or "—")
    t.add_row("v2 infohash", creation.info_hash_v2 or "—")
    t.add_row("hybrid", "yes" if (creation.info_hash_v1 and creation.info_hash_v2) else "no")
    up = result.manifest.get("upstream") or {}
    if up.get("repoId"):
        t.add_row("upstream", f"{up['repoId']} @ {up['commit'][:12]}")
    if result.manifest.get("expires"):
        t.add_row(
            "freshness",
            f"version {result.manifest.get('version')} until {result.manifest['expires']}",
        )
    console.print(t)
    # Never soft-wrap a magnet: the line is meant to be copied, and a wrap
    # inside the URI breaks it in terminals and transcripts.
    console.print(f"[bold]magnet:[/bold] {creation.magnet}", soft_wrap=True)

    # The report ships with the pack; a green "Packed" over a red report teaches
    # users to ignore the one output that is the product.
    summary = result.report.summary if result.report is not None else {}
    failed = [c for c in (result.report.checks if result.report else []) if c.status == ck.FAIL]
    if failed:
        for c in failed:
            err.print(f"[red]✗ {c.title}: {c.detail}[/red]")
        err.print(
            f"[red]{len(failed)} check(s) failed. The pack is on disk for debugging, "
            "but do not publish it.[/red]"
        )
        err.print(
            "[cyan]hint:[/cyan] fix the payload and re-pack; pass --allow-check-failures "
            "only if you know why the check fails"
        )
        if not allow_check_failures:
            raise typer.Exit(1)
    else:
        extra = f", {summary.get('warn', 0)} warned" if summary.get("warn") else ""
        console.print(f"[green]✓[/green] {summary.get('pass', 0)} checks passed{extra}")


@app.command(rich_help_panel="Transfer")
def seed(
    torrent_file: Path = typer.Argument(..., help=".torrent file to seed"),
    save_path: Path = typer.Option(
        Path("."), "--save-path", help="Dir containing the torrent's files"
    ),
    port: int = typer.Option(6881, "--port", help="Listen port"),
    bind: str = typer.Option(
        "0.0.0.0",
        "--bind",
        help="Listen interface (use 127.0.0.1 to avoid firewall prompts when testing locally)",
    ),
    bind_interface: str = typer.Option(
        None,
        "--bind-interface",
        help="Pin libtorrent to this network device (a VPN tun/utun name, for "
        "example). Refuses to start if the device is missing; UPnP, NAT-PMP and "
        "LSD are off in this mode. Does not cover webseed or catalog fetches.",
    ),
    allow_private_webseeds: bool = typer.Option(
        False,
        "--allow-private-webseeds",
        help="Also permit loopback/private trackers and webseeds (a LAN mirror).",
    ),
    no_upnp: bool = typer.Option(
        False,
        "--no-upnp",
        help="Do not ask the router to forward the BitTorrent port (UPnP/NAT-PMP). "
        "It is on by default, which changes state on the router for the life of the process.",
    ),
) -> None:
    """Seed an already-downloaded model. Ctrl-C to stop."""
    torrent_file = Path(torrent_file)
    if not torrent_file.exists():
        err.print(f"[red]no such file: {torrent_file}[/red]")
        raise typer.Exit(2)
    ti = tr.torrent_metadata(torrent_file)
    # The torrent's name is the directory it expects under --save-path; passing
    # the model directory itself is the classic miss and used to seed nothing
    # while printing success.
    expected = save_path / ti["name"]
    if not expected.is_dir():
        err.print(
            f"[red]no {ti['name']} under {save_path}[/red]\n"
            f"[cyan]hint:[/cyan] --save-path is the *parent* of the model directory; "
            f"expected {expected}"
        )
        raise typer.Exit(2)
    ses = engine.make_session(
        listen=f"{bind}:{port}",
        allow_private_webseeds=allow_private_webseeds,
        upnp=not no_upnp,
        interface=bind_interface,
    )
    if bind_interface:
        console.print(f"[dim]{engine.INTERFACE_NOTE.format(device=bind_interface)}[/dim]")
    handle = engine.add_torrent(
        ses,
        torrent_file,
        save_path,
        seed_mode=True,
        allow_private_webseeds=allow_private_webseeds,
    )
    real_port = engine.listening_port(ses)
    if real_port and real_port != port:
        console.print(
            f"[yellow]⚠ port {port} was busy — libtorrent moved to {real_port}. "
            f"Tell peers {bind}:{real_port}, or pick another --port.[/yellow]"
        )
    console.print(
        f"[green]✓[/green] Seeding [bold]{ti['name']}[/bold] on port {real_port or port} "
        f"({_size(ti['totalSize'])}) — Ctrl-C to stop"
    )
    try:
        engine.seed_forever(ses, handle, progress=_progress_line)
    except KeyboardInterrupt:
        console.print("\n[bold]stopped.[/bold]")


@app.command(rich_help_panel="Transfer")
def get(
    source: str = typer.Argument(
        ..., help="org/model from a catalog, a .torrent file, or a magnet URI"
    ),
    dest: Path = typer.Option(None, "--dest", help="Download dir"),
    manifest_path: Path = typer.Option(None, "--manifest", help="manifest.json to verify against"),
    peer: list[str] = typer.Option(
        None, "--peer", metavar="HOST:PORT", help="Direct peer (repeatable)"
    ),
    no_seed: bool = typer.Option(False, "--no-seed", help="Exit after download instead of seeding"),
    runner: str = typer.Option(
        "hf",
        "--runner",
        help="Landing zone(s), comma-separated: hf | ollama | hf,ollama | none",
    ),
    accept_new_key: bool = typer.Option(
        False,
        "--accept-new-key",
        help="Accept a publisher key that differs from the pinned one (rotation). "
        "First contact is pinned automatically; a changed key is a hard failure.",
    ),
    allow_pickle: bool = typer.Option(
        False,
        "--allow-pickle",
        help="Permit exec-risk files (the pickle family) in the payload. Off by "
        "default: loading one can run the publisher's code.",
    ),
    timeout: float = typer.Option(
        0,
        "--timeout",
        help="Absolute seconds before giving up (0 = no cap). Stalling is what "
        "ends a transfer normally: 10 minutes with no new bytes is reported.",
    ),
    allow_private_webseeds: bool = typer.Option(
        False, "--allow-private-webseeds", help="Permit loopback/private webseeds (testing)"
    ),
    no_dht: bool = typer.Option(
        False,
        "--no-dht",
        help="Do not join the DHT; use only --peer, trackers and webseeds. "
        "Ignored when a daemon runs the transfer.",
    ),
    no_upnp: bool = typer.Option(
        False,
        "--no-upnp",
        help="Do not ask the router to forward the BitTorrent port (UPnP/NAT-PMP). "
        "It is on by default, which changes state on the router for the life of the process.",
    ),
    bind_interface: str = typer.Option(
        None,
        "--bind-interface",
        help="Pin libtorrent to this network device (a VPN tun/utun name, for "
        "example). Refuses to start if the device is missing; UPnP, NAT-PMP and "
        "LSD are off in this mode. Does not cover webseed or catalog fetches.",
    ),
    catalog: str = typer.Option(
        None,
        "--catalog",
        help="Catalog dir or index.json URL for org/model lookup "
        "(default: $PLANULA_CATALOG or ~/.planula/catalog)",
    ),
    no_daemon: bool = typer.Option(False, "--no-daemon", help="Run inline even if a daemon is up"),
    require_manifest: bool = typer.Option(
        False,
        "--require-manifest",
        help="Fail (exit 1) when the transfer has no signed manifest, instead of "
        "downloading unverified. For automation that must not accept bare torrents.",
    ),
    daemon_url_opt: str = typer.Option(
        None, "--url", "--daemon-url", help="Daemon URL (default $PLANULA_DAEMON)"
    ),
    min_endorsements: int = typer.Option(
        0,
        "--min-endorsements",
        help="Require N community endorsements (valid signatures, matching "
        "revision, non-revoked endorsers) before installing",
    ),
) -> None:
    """Download a model, verify it, land it, and keep seeding.

    With a daemon running the transfer is handed to it, so it survives this
    command exiting.
    """
    runners = [r.strip() for r in runner.split(",") if r.strip()]
    bad_runners = [r for r in runners if r not in ("hf", "ollama", "none")]
    if bad_runners or not runners:
        err.print(
            f"[red]unknown --runner value(s): {', '.join(bad_runners) or '(empty)'}[/red]\n"
            "[cyan]hint:[/cyan] --runner hf | ollama | hf,ollama | none"
        )
        raise typer.Exit(2)

    m = None
    m_was_from_catalog = False
    cat_source = catalog or os.environ.get("PLANULA_CATALOG") or str(keys.DEFAULT_DIR / "catalog")
    src_path = Path(source) if not source.startswith("magnet:") else None

    # --- resolve source -----------------------------------------------------
    if source.startswith("magnet:"):
        # Metadata (name, files) arrives from a peer or the DHT; there is no
        # local file to stat. This used to fall through to "no such file"
        # because only a path source was considered.
        pass
    elif src_path is not None and src_path.exists():
        pass  # a .torrent file
    elif src_path is not None and "/" in source:
        # looks like org/model -> catalog lookup
        try:
            m, entry, revoked = cat.resolve_manifest(cat_source, source)
            m_was_from_catalog = True
            cat.check_not_revoked(m, revoked)  # early exit before any bytes move
            torrent_file = cat.resolve_torrent_file(cat_source, entry)
            if torrent_file:
                # Bind the catalog's .torrent to the *signed* magnet (v1 btih,
                # v2 btmh, file list) before downloading. A swapped torrent
                # would otherwise only be caught after the payload landed.
                from planula import checks as ck

                status, detail = ck.check_torrent_matches(torrent_file, m)
                if status == ck.FAIL:
                    err.print(f"[red]{detail}[/red]")
                    raise typer.Exit(2)
                if status == ck.SKIP:
                    console.print(f"[dim]torrent: {detail}[/dim]")
                source = torrent_file
                src_path = Path(torrent_file)
                # Keep the signed manifest beside the cached torrent. The cache
                # is one flat directory for every model, so it cannot be called
                # manifest.json; `get` looks for <torrent>.manifest.json. Without
                # it, downloading again from the cached torrent ran with no
                # publisher to check against and printed the unverified warning.
                # Only when the catalog's torrent went into the cache. Resolved,
                # because $HOME is often a symlink (/tmp -> /private/tmp) and the
                # cache path comes back resolved while DEFAULT_DIR is not.
                if fsutil.is_within(keys.DEFAULT_DIR / "torrents", src_path):
                    fsutil.atomic_write_json(src_path.with_suffix(".manifest.json"), m, mode=0o644)
            else:
                source = m["magnet"]  # needs peers/DHT for metadata
                src_path = None
            console.print(f"[dim]resolved {m['modelId']} via catalog[/dim]")
        except FileNotFoundError as e:
            err.print(f"[red]{e}[/red]")
            raise typer.Exit(2) from None
        except netguard.FetchError as e:
            # A network failure is not "the model does not exist". The catalog
            # is a lookup service, not a dependency of the transfer, so say
            # which one failed and what still works without it.
            err.print(
                f"[red]catalog did not answer: {e.url or cat_source}[/red]\n"
                "[cyan]hint:[/cyan] a .torrent file or magnet from the same "
                "publisher downloads without any catalog",
                soft_wrap=True,
            )
            raise typer.Exit(2) from e
        except cat.CatalogError as e:
            if "not in catalog" in str(e) or "no such file" in str(e):
                err.print(
                    f"[red]{e}[/red]\n[cyan]hint:[/cyan] `planula catalog add <packed-dir> "
                    f"--catalog {cat_source}` or pass a .torrent/magnet directly",
                    soft_wrap=True,
                )
            else:
                err.print(f"[red]{e}[/red]")
            raise typer.Exit(2) from e
    else:
        err.print(f"[red]no such file: {src_path or source}[/red]")
        raise typer.Exit(2)

    # --- locate manifest: explicit > next to the .torrent > catalog ----------
    if m is None:
        if manifest_path:
            m = mf.load_manifest(manifest_path)
        elif src_path is not None and (src_path.parent / "manifest.json").exists():
            m = mf.load_manifest(src_path.parent / "manifest.json")
        elif (
            src_path is not None and (src_path.parent / f"{src_path.stem}.manifest.json").is_file()
        ):
            # The torrent cache holds one directory for every model, so the
            # manifest is named after the torrent instead of being called
            # manifest.json. Without this, re-downloading from the cached
            # torrent skipped publisher verification.
            m = mf.load_manifest(src_path.parent / f"{src_path.stem}.manifest.json")

    # --- validate the manifest before any byte moves -------------------------
    # check_shape re-derives everything it can (modelId form, every payload
    # path via check_rel_path, types, signature presence). A malformed or
    # path-escaping manifest is refused here, not after a download, and not by
    # verify_directory alone — that runs on bytes that already landed.
    if m is not None:
        try:
            mf.check_shape(m)
        except mf.VerificationError as e:
            err.print(
                f"[red]refusing malformed manifest: {e}[/red]\n"
                "[cyan]hint:[/cyan] re-fetch the pack's manifest.json from the "
                "publisher/catalog; do not pass a hand-edited one"
            )
            raise typer.Exit(2) from e
        except (KeyError, TypeError, ValueError) as e:
            err.print(f"[red]refusing malformed manifest: {e!r}[/red]")
            raise typer.Exit(2) from e

    # exec-risk is decided by the *path*, never by the manifest's own flag: a
    # publisher that ships pytorch_model.bin with "execRisk": false is exactly
    # the case this gate exists for. Either source saying "risky" refuses.
    if m is not None and not allow_pickle:
        risky = []
        for f in m["files"]:
            _fmt, risk = mf.classify_file(f["path"])
            if risk or f.get("execRisk"):
                risky.append(f["path"])
        if risky:
            listed = ", ".join(risky[:5]) + (f" (+{len(risky) - 5} more)" if len(risky) > 5 else "")
            err.print(
                f"[red]refusing exec-risk file(s): {listed}[/red]\n"
                "[red]pickle-family formats (pickle, torch .bin/.pt, .pkl) execute code "
                "when loaded, and the manifest's own execRisk flag is not trusted to "
                "declare it — the file extension decides.[/red]\n"
                "[cyan]hint:[/cyan] ask the publisher for a safetensors/GGUF pack, or "
                "re-run with --allow-pickle if you accept code execution by this "
                "publisher"
            )
            raise typer.Exit(2)

    if dest is None:
        # With a manifest there is a model id to name the folder after. Without
        # one — a magnet, or a bare .torrent — libtorrent already creates the
        # torrent's own top-level directory inside the save path, so the root
        # is the whole destination; naming it after `src_path.stem` (or the
        # "magnet-download" placeholder) nested the payload twice.
        dest = DEFAULT_DOWNLOADS / m["modelId"].replace("/", "__") if m else DEFAULT_DOWNLOADS
    # Absolute from here on. The daemon resolves `dest` (and a relative
    # .torrent path) against *its* working directory, so `--dest ./downloads`
    # used to land the files next to whatever directory the daemon was
    # started in, which is not what the person typing the command meant.
    dest = Path(dest).expanduser().resolve()

    # --- transfer: daemon if available, else inline ---------------------------
    alive = None if no_daemon else dm.ping(daemon_url_opt)
    if alive is not None and allow_private_webseeds:
        # The daemon decides SSRF policy for its whole session, and `/add` has
        # no channel for this flag, so the per-command opt-out was silently
        # ignored and the download just failed. Say so, and say the fix.
        err.print(
            "[red]--allow-private-webseeds cannot be applied to a running daemon[/red]\n"
            "[cyan]hint:[/cyan] restart the daemon with the flag, or add "
            "`--no-daemon` to run this transfer inline"
        )
        raise typer.Exit(2)
    if alive is not None:
        # always a download here; seed_mode is only for `planula seed`
        # A relative source is resolved here, not in the daemon's cwd.
        daemon_source = (
            source if source.startswith("magnet:") else str(Path(source).expanduser().resolve())
        )
        try:
            res = dm.add(daemon_url_opt, daemon_source, str(dest), peers=peer, seed=False)
        except urllib.error.HTTPError as e:
            # The daemon confines writes to its download root; say why rather
            # than printing a traceback for what is usually a `--downloads` typo.
            # The body is JSON; a raw wrapper is not a sentence.
            body = e.read().decode("utf-8", "replace").strip()
            try:
                body = fsutil.loads_json(body).get("error") or body
            except (ValueError, AttributeError):
                pass
            err.print(f"[red]daemon refused the download:[/red] {body}")
            raise typer.Exit(2) from e
        if res.get("alreadyActive"):
            console.print(
                "[dim]already on this node — watching the existing transfer "
                "(`planula status` to watch it later)[/dim]"
            )
        else:
            console.print(
                "[dim]using daemon (transfer survives this command; `planula status` to watch)[/dim]"
            )
        tid = res["id"]

        def _dp(t: dict) -> None:
            pct = (t["progress"] or 0) * 100
            if not sys.stderr.isatty():
                bucket = int(pct // 10)
                if bucket == _PROGRESS_BUCKET["pct"]:
                    return
                _PROGRESS_BUCKET["pct"] = bucket
                sys.stderr.write(f"  {pct:5.1f}%  peers:{t['peers']}\n")
                sys.stderr.flush()
                return
            bar_len = 24
            filled = int((t["progress"] or 0) * bar_len)
            bar = "█" * filled + "░" * (bar_len - filled)
            sys.stderr.write(
                f"\r  {bar} {pct:5.1f}%  "
                f"↓{t['downloadRate'] / 1e6:6.1f}MB/s ↑{t['uploadRate'] / 1e6:5.1f}MB/s  "
                f"peers:{t['peers']:<3}"
            )
            sys.stderr.flush()

        try:
            t = dm.wait_until_settled(daemon_url_opt, tid, timeout=timeout, progress=_dp)
        except (TimeoutError, engine.EngineError) as e:
            sys.stderr.write("\n")
            err.print(f"[red]{e}[/red]")
            raise typer.Exit(1) from e
        sys.stderr.write("\n")
        torrent_name = t["name"]
        size = _size(t["totalWanted"] or 0)
        console.print(f"[bold]{torrent_name}[/bold] — {size} → {dest}")
        if no_seed:
            dm._request(dm.daemon_url(daemon_url_opt), "POST", "/stop", {"id": tid})
    else:
        # The daemon confines and creates its own destination; the inline
        # session needs the directory to exist before the first piece lands.
        dest.mkdir(parents=True, exist_ok=True)
        ses = engine.make_session(
            dht=not no_dht,
            allow_private_webseeds=allow_private_webseeds,
            upnp=not no_upnp,
            interface=bind_interface,
        )
        if bind_interface:
            console.print(f"[dim]{engine.INTERFACE_NOTE.format(device=bind_interface)}[/dim]")
        peers = _parse_peers(peer)
        handle = engine.add_torrent(
            ses,
            source,
            dest,
            peers=peers,
            allow_private_webseeds=allow_private_webseeds,
        )
        if source.startswith("magnet:"):
            console.print("[dim]fetching metadata via peers/DHT...[/dim]")
            # An unbounded --timeout must not mean "wait forever for a peer to
            # say what the torrent even is": that is the zero-peer dead end.
            engine.wait_for_metadata(ses, handle, timeout=min(timeout, 180) if timeout else 180)

        ti = handle.torrent_file()
        console.print(
            f"[bold]{ti.name()}[/bold] — {_size(ti.size_on_disk())}, "
            f"{ti.num_files()} files → {dest}"
        )
        engine.run_until_complete(ses, handle, progress=_progress_line, timeout=timeout)
        sys.stderr.write("\n")
        torrent_name = ti.name()

    # verify: signatures + per-file hashes (the trust root, not the transport)
    if m:
        try:
            with console.status("Verifying signature..."):
                res = mf.verify_manifest(
                    m,
                    accept_new_key=accept_new_key,
                    # The catalog chose this key, even when `source` was the
                    # torrent path that the catalog resolved.
                    tofu_source=str(catalog) if catalog else source,
                )
        except keys.KeyMismatchError as e:
            err.print(
                f"[red]{e}[/red]\n[cyan]hint:[/cyan] confirm the new fingerprint with the "
                "publisher out of band; re-run with --accept-new-key only if it is genuine"
            )
            raise typer.Exit(2) from e
        except mf.VerificationError as e:
            err.print(f"[red]manifest verification failed: {e}[/red]")
            raise typer.Exit(2) from e
        console.print(f"[green]✓[/green] Signed by {res['publisher']} ({res['keyId']})")
        if res.get("tofu") == "pinned":
            # The only unauthenticated trust decision in the system, so it is
            # the one thing worth saying out loud: whoever served the pack
            # chose this key. It is recorded in known_publishers.json.
            # One sentence per line: rich wraps to the terminal and the
            # continuation would start at column 0 mid-clause.
            console.print(
                f"  [yellow]first contact with {res['publisher']}[/yellow] — "
                f"nothing vouched for this key but {catalog or source}",
                highlight=False,
            )
            console.print(
                "  [dim]Verify the fingerprint out of band if the pack matters.[/dim]",
                highlight=False,
            )
            console.print(
                "  [dim]Pinned in known_publishers.json; a later change is refused.[/dim]",
                highlight=False,
            )
        if res.get("tofu") == "rotated":
            # The one trust-anchor change in the system used to print exactly
            # the same line as a routine success.
            err.print(
                "[yellow]⚠ the pinned key for this publisher changed; "
                "--accept-new-key re-pinned it[/yellow]"
            )
        with console.status("Verifying file hashes..."):
            bad = mf.verify_directory(dest, m)
        if bad:
            for b in bad:
                err.print(f"[red]✗ {b}[/red]")
            err.print(
                "[red]verification FAILED — not landing these files in a runner[/red]\n"
                f"[yellow]the bytes remain in {dest}; delete them or fix the source[/yellow]"
            )
            raise typer.Exit(1)
        console.print(f"[green]✓[/green] All {len(m['files'])} files verified")

        # The rest of the suite, on the bytes that just landed. Signature and
        # hashes are the trust root, not the whole claim: path safety, pickle
        # refusal, format structure, declared sizes and the torrent binding are
        # also checked. The webseed floor is left to `planula verify`, which
        # probes the network without holding a finished download hostage.
        from planula import checks as ck

        with console.status("Running checks..."):
            report = ck.run_checks(
                m,
                content_dir=dest,
                torrent_file=str(src_path) if src_path and src_path.suffix == ".torrent" else None,
                check_webseeds=False,
                allow_private_webseeds=allow_private_webseeds,
                tofu=True,
                accept_new_key=accept_new_key,
                # verify_directory ran above, on these same bytes
                content_verified=True,
                allow_pickle=allow_pickle,
            )
        failed = [c for c in report.checks if c.status == ck.FAIL]
        if failed:
            for c in failed:
                err.print(f"[red]✗ {c.title}: {c.detail}[/red]")
            err.print(
                "[red]checks FAILED — not landing these files in a runner[/red]\n"
                f"[yellow]the bytes remain in {dest}; delete them or fix the source[/yellow]"
            )
            raise typer.Exit(1)
        cs = report.summary
        warned = f", {cs.get('warn', 0)} warned" if cs.get("warn") else ""
        console.print(f"[green]✓[/green] {cs.get('pass', 0)} checks passed{warned}")

        # community layer: endorsements by keys other than the publisher
        if min_endorsements > 0 and not m_was_from_catalog:
            err.print(
                "[red]--min-endorsements needs a catalog manifest to count endorsements "
                "against[/red]\n[cyan]hint:[/cyan] pass org/model with --catalog <dir|url>"
            )
            raise typer.Exit(2)
        if min_endorsements > 0 or m_was_from_catalog:
            from planula import endorse as en

            try:
                count, valid, problems = en.count_endorsements(m, cat_source, content_dir=dest)
            except Exception as eo:  # noqa: BLE001 — advisory, never blocks silently
                count, valid, problems = 0, [], [str(eo)]
            if count:
                orgs = ", ".join(sorted({e.get("org", "?") for e in valid}))
                console.print(f"[green]◈[/green] Endorsed by {count} community verifier(s): {orgs}")
            for p in problems[:3]:
                console.print(f"  [dim]· {p}[/dim]")
            if count < min_endorsements:
                err.print(
                    f"[red]only {count} valid endorsement(s), "
                    f"--min-endorsements {min_endorsements} required — aborting[/red]\n"
                    "[cyan]hint:[/cyan] endorsements accumulate as community "
                    "members run `planula endorse` on verified downloads"
                )
                raise typer.Exit(1)
    else:
        if require_manifest:
            err.print(
                "[red]no manifest found — --require-manifest was given[/red]\n"
                "[cyan]hint:[/cyan] fetch org/model from a catalog, or a .torrent that "
                "sits beside its manifest.json"
            )
            raise typer.Exit(1)
        console.print(
            "[yellow]⚠ no manifest found — downloaded without publisher verification[/yellow]"
        )

    # landing zones
    if m and "hf" in runners:
        # The bytes are downloaded and verified by now; a landing-zone problem
        # must not turn that into a traceback. The web UI reports the same
        # failure as a note, so the CLI does too.
        try:
            snapshot = hf_cache.install_to_hf_cache(m["modelId"], m, dest, torrent_name)
        except (OSError, ValueError) as e:
            console.print(
                f"[yellow]⚠ could not install to the HF cache: {e}[/yellow]\n"
                f"  the verified files are at {dest}; set HF_HOME to a writable "
                "cache, or pass --runner none to skip landing.",
                soft_wrap=True,
            )
        else:
            console.print(f"[green]✓[/green] Installed to HF cache: {snapshot}", soft_wrap=True)
            ggufs = hf_cache.find_in_snapshot(snapshot, ".gguf")
            if ggufs:
                g = ggufs[0]
                # soft_wrap: these are commands to copy, not prose to reflow.
                console.print(f"  llama.cpp: {hf_cache.llamacpp_hint(g)}", soft_wrap=True)
                console.print(
                    f"  lmstudio: {hf_cache.lmstudio_import_hint(g, m['modelId'])}",
                    soft_wrap=True,
                )
            console.print(
                f"  load with transformers: from_pretrained({m['modelId']!r}, "
                "local_files_only=True)"
            )
            if "ollama" not in runners and ollama_runner.ollama_installed():
                console.print(
                    "  [dim]ollama:   re-run with --runner ollama to auto-import (zero-copy)[/dim]"
                )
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
            raise typer.Exit(1) from e

    if alive is not None:
        if no_seed:
            console.print("[bold]done.[/bold] (paused in daemon — not seeding)")
        else:
            console.print(
                "[bold]seeding in the daemon[/bold] — every download founds a reef. "
                "(`planula status` to watch, `planula stop <id>` to pause)"
            )
        return
    if no_seed:
        console.print("[bold]done.[/bold] (not seeding — one-shot download)")
        return
    console.print("[bold]seeding — every download founds a reef. Ctrl-C to stop.[/bold]")
    try:
        engine.seed_forever(ses, handle, progress=_progress_line)
    except KeyboardInterrupt:
        console.print("\n[bold]stopped.[/bold]")


@app.command(rich_help_panel="Inspect")
def identity(
    path: Path = typer.Argument(..., help="Model directory, .gguf or .safetensors"),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable card"),
    compare: Path = typer.Option(
        None, "--compare", help="Another directory or file to compare against"
    ),
) -> None:
    """Describe a model's structure and tokenizer, and compare two copies.

    This is the check that still works when the hash is the thing you doubt: it
    reads the container itself. A "different" verdict is a fact. A "same" one
    is not proof — two fine-tunes of one base share both.
    """
    from . import identity as ident

    try:
        first = ident.card_for(path)
        if compare is not None:
            second = ident.card_for(compare)
            if as_json:
                console.print_json(json.dumps(ident.compare(first, second), indent=2))
                return
            verdict = ident.compare(first, second)
            console.print(f"{path} vs {compare}")
            for field in ("structure", "tokenizer"):
                value = verdict[field]
                style = {"same": "green", "different": "red"}.get(value, "yellow")
                console.print(f"  {field}: [{style}]{value}[/{style}]")
            if verdict["onlyInFirst"] or verdict["onlyInSecond"]:
                console.print(
                    f"  files only in one side: "
                    f"{', '.join(verdict['onlyInFirst'] + verdict['onlyInSecond'])}"
                )
            if verdict["structure"] == "same" and verdict["tokenizer"] == "same":
                console.print(
                    "  [dim]same shapes and same vocabulary — consistent with a "
                    "re-quantisation, and also with a fine-tune of the same base. "
                    "This is not proof that the weights match.[/dim]"
                )
            elif verdict["structure"] == "different":
                console.print(
                    "  [dim]different shapes mean these are not the same model, "
                    "whatever the file names say.[/dim]"
                )
            else:
                console.print(
                    "  [dim]no file names in common, so nothing matched up to "
                    "compare. Compare like for like — two packs, or two copies of "
                    "one file.[/dim]"
                )
            return
        if as_json:
            console.print_json(json.dumps(first, indent=2))
            return
        table = Table(show_header=True, box=None)
        table.add_column("file")
        table.add_column("format")
        table.add_column("tensors", justify="right")
        table.add_column("params", justify="right")
        table.add_column("arch")
        for c in first:
            if "error" in c:
                table.add_row(c["file"], "unreadable", "—", "—", c["error"][:40])
                continue
            table.add_row(
                c["file"],
                c["format"],
                str(c["tensors"]),
                _count(c["parameters"]),
                str(c.get("architecture") or "—"),
            )
        console.print(table)
        for c in first:
            if "error" in c:
                continue
            console.print(f"  {c['file']}")
            console.print(f"    structure  {c['structuralDigest'][:32]}", soft_wrap=True)
            tok = c.get("tokenizerDigest")
            if tok:
                console.print(f"    tokenizer  {tok[:32]}", soft_wrap=True)
            else:
                console.print("    tokenizer  not in this file")
    except ident.IdentityError as e:
        err.print(f"[red]{e}[/red]")
        raise typer.Exit(2) from e
    if any("error" in c for c in first):
        raise typer.Exit(2)


def _count(n: int) -> str:
    return f"{n / 1e9:.2f}B" if n >= 1e9 else f"{n / 1e6:.0f}M"


@app.command(rich_help_panel="Inspect")
def info(source: Path = typer.Argument(..., help=".torrent file or manifest.json")) -> None:
    """Show torrent/manifest metadata."""
    source = Path(source)
    if not source.is_file():
        err.print(f"[red]no such file: {source}[/red]")
        raise typer.Exit(2)
    try:
        if source.name == "manifest.json" or source.suffix == ".json":
            m = mf.load_manifest(source)
            console.print_json(json.dumps(m, indent=2))
            return
        console.print_json(json.dumps(tr.torrent_metadata(source), indent=2))
    except Exception as e:  # noqa: BLE001
        err.print(f"[red]cannot read {source}: {e}[/red]")
        raise typer.Exit(2) from e


# The help lists commands in the order someone needs them. Definition order is
# an implementation detail and reads like one.
_HELP_ORDER = [
    "init",
    "doctor",
    "get",
    "status",
    "stop",
    "daemon",
    "seed",
    # publish, in the order the work happens: a key, a pack, a catalog,
    # something to serve it from, then other people's vouching
    "keygen",
    "pack",
    "catalog",
    "webseed",
    "endorse",
    "keys",
    # inspect: the verdict first, then the two things that answer questions
    # a verdict cannot
    "verify",
    "identity",
    "info",
    "web",
]


def _rank(order: list[str]):
    def key(cmd) -> int:  # noqa: ANN001 — typer CommandInfo
        name = getattr(cmd, "name", None)
        if not name and getattr(cmd, "callback", None) is not None:
            name = cmd.callback.__name__
        try:
            return order.index(name)
        except ValueError:
            return len(order)

    return key


app.registered_commands.sort(key=_rank(_HELP_ORDER))
catalog_app.registered_commands.sort(key=_rank(["init", "add", "list", "revoke", "verify"]))


def main() -> None:
    try:
        app()
    except (typer.Exit, typer.Abort, SystemExit, KeyboardInterrupt):
        raise
    except (
        cat.CatalogError,
        mf.ManifestError,
        publish.PublishError,
        tr.TorrentError,
        keys.KeyMismatchError,
        dm.DaemonError,
        engine.EngineError,
        OSError,
        ValueError,
    ) as e:
        # A libtorrent refusal, a dead swarm or a refused file list is a
        # sentence, not a traceback that reads like a bug in Planula.
        err.print(f"[red]error: {e}[/red]")
        raise SystemExit(2) from e


if __name__ == "__main__":
    main()
