"""`planula doctor` — find out why an install will not work, before a 40 GB
download fails halfway.

Every check is local, read-mostly, and safe to run in CI. Optional pieces
(Ollama, a running daemon, a catalog) report `warn`, never `fail`: Planula is
useful without them.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

from . import __version__

OK = "ok"
WARN = "warn"
FAIL = "fail"

#: Threshold below which we warn rather than fail — a small model still fits.
MIN_FREE_BYTES = 5 * 1024**3


class Check:
    __slots__ = ("id", "title", "status", "detail", "hint")

    def __init__(self, id: str, title: str, status: str, detail: str, hint: str = ""):
        self.id = id
        self.title = title
        self.status = status
        self.detail = detail
        self.hint = hint

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "status": self.status,
            "detail": self.detail,
            "hint": self.hint,
        }


class Report:
    def __init__(self, checks: list[Check]):
        self.checks = checks

    @property
    def summary(self) -> dict[str, int]:
        out = {OK: 0, WARN: 0, FAIL: 0}
        for c in self.checks:
            out[c.status] = out.get(c.status, 0) + 1
        return out

    def ok(self) -> bool:
        return self.summary[FAIL] == 0

    def as_dict(self) -> dict:
        return {
            "version": __version__,
            "summary": self.summary,
            "ok": self.ok(),
            "checks": [c.as_dict() for c in self.checks],
        }

    def to_json(self) -> str:
        return json.dumps(self.as_dict(), indent=2)


def _port_free(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def _check_python() -> Check:
    v = sys.version_info
    detail = f"Python {platform.python_version()} ({platform.python_implementation()}) on {platform.platform()}"
    if v < (3, 11):
        return Check(
            "python", "Python version", FAIL, detail, "Planula needs Python 3.11 or newer."
        )
    if v >= (3, 14):
        return Check(
            "python",
            "Python version",
            WARN,
            detail,
            "Newer than the tested range (3.11-3.13); libtorrent wheels may lag.",
        )
    return Check("python", "Python version", OK, detail)


def _check_module(
    module: str, title: str, *, dist: str | None = None, required: bool = True
) -> Check:
    try:
        mod = __import__(module)
    except Exception as e:  # noqa: BLE001 — any import failure is the finding
        return Check(
            module,
            title,
            FAIL if required else WARN,
            f"import failed: {e}",
            f"reinstall Planula (`uv tool install --force planula`) or install `{dist or module}`.",
        )
    version = getattr(mod, "__version__", None) or getattr(mod, "version", None)
    if version is None:
        try:
            from importlib.metadata import version as dist_version

            version = dist_version(dist or module)
        except Exception:  # noqa: BLE001
            version = "unknown"
    return Check(module, title, OK, f"{dist or module} {version}")


def _check_libtorrent_v2() -> Check:
    """libtorrent must be new enough for BEP 52 (2.0.0+)."""
    try:
        import libtorrent as lt
    except Exception as e:  # noqa: BLE001
        return Check(
            "libtorrent-v2",
            "BitTorrent v2 support",
            FAIL,
            f"import failed: {e}",
            "Install a libtorrent wheel with 2.x support.",
        )
    raw = getattr(lt, "__version__", "0")
    try:
        major = int(str(raw).split(".")[0])
    except ValueError:
        major = 0
    if major < 2:
        return Check(
            "libtorrent-v2",
            "BitTorrent v2 support",
            FAIL,
            f"libtorrent {raw}",
            "BitTorrent v2 (BEP 52) needs libtorrent 2.x.",
        )
    return Check("libtorrent-v2", "BitTorrent v2 support", OK, f"libtorrent {raw}")


def _short(path: object) -> str:
    """Home-relative path for display.

    A deep `$PLANULA_HOME` used to fold mid-token in the table, which made the
    path unreadable and uncopyable. `~` keeps it short and still exact.
    """
    text = str(path)
    home = str(Path.home())
    if text == home:
        return "~"
    if text.startswith(home + os.sep):
        return "~" + text[len(home) :]
    return text


def _check_home() -> Check:
    from .keys import DEFAULT_DIR

    home = DEFAULT_DIR
    try:
        home.mkdir(parents=True, exist_ok=True)
        # A shared probe name made two concurrent `planula doctor` runs report a
        # false failure when one unlinked the other's file.
        with tempfile.NamedTemporaryFile(dir=home, prefix=".doctor-probe-"):
            pass
    except OSError as e:
        return Check(
            "home",
            "State directory",
            FAIL,
            f"{_short(home)}: {e}",
            "Set PLANULA_HOME to a writable directory.",
        )
    return Check("home", "State directory", OK, _short(home))


def _check_disk() -> Check:
    from .keys import DEFAULT_DIR

    target = DEFAULT_DIR
    try:
        target.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(target).free
    except OSError as e:
        return Check("disk", "Free disk space", FAIL, str(e), "Choose a different PLANULA_HOME.")
    human = f"{_short(target)}: {free / 1e9:.1f} GB free"
    if free < MIN_FREE_BYTES:
        return Check(
            "disk",
            "Free disk space",
            WARN,
            human,
            "Models are large. Free space or point PLANULA_HOME at another volume.",
        )
    return Check("disk", "Free disk space", OK, human)


def _check_hf_cache() -> Check:
    hf_home = os.environ.get("HF_HOME")
    base = Path(hf_home) / "hub" if hf_home else Path.home() / ".cache" / "huggingface" / "hub"
    try:
        base.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=base, prefix=".doctor-probe-"):
            pass
    except OSError as e:
        return Check(
            "hf-cache",
            "Hugging Face cache",
            FAIL,
            f"{_short(base)}: {e}",
            "Set HF_HOME to a writable directory; --runner hf needs it.",
        )
    same_fs = _same_filesystem(base)
    note = (
        "same filesystem (zero-copy hardlinks available)"
        if same_fs
        else "different filesystem from PLANULA_HOME (landing will copy)"
    )
    return Check(
        "hf-cache", "Hugging Face cache", OK if same_fs else WARN, f"{_short(base)} — {note}"
    )


def _same_filesystem(other: Path) -> bool:
    from .keys import DEFAULT_DIR

    try:
        DEFAULT_DIR.mkdir(parents=True, exist_ok=True)
        other.mkdir(parents=True, exist_ok=True)
        return os.stat(DEFAULT_DIR).st_dev == os.stat(other).st_dev
    except OSError:
        return False


def _check_ollama() -> Check:
    exe = shutil.which("ollama")
    if not exe:
        return Check(
            "ollama",
            "Ollama (optional)",
            WARN,
            "not found on PATH",
            "Install from https://ollama.com to use --runner ollama.",
        )
    return Check("ollama", "Ollama (optional)", OK, exe)


def _check_daemon() -> Check:
    from . import daemon as dm

    url = dm.daemon_url()
    try:
        st = dm.ping(url)
    except Exception:  # noqa: BLE001
        st = None
    if st is None:
        return Check(
            "daemon",
            "Daemon (optional)",
            WARN,
            f"not running at {url}",
            "Start one with `planula daemon` to keep seeding between commands.",
        )
    return Check("daemon", "Daemon (optional)", OK, f"{url} — v{st.get('version')}")


def _check_publisher_key() -> Check:
    from . import keys

    if keys.KEY_FILE.is_file():
        try:
            rec = keys.load_publisher()
            mode = oct(keys.KEY_FILE.stat().st_mode & 0o777)
            if keys.KEY_FILE.stat().st_mode & 0o077:
                return Check(
                    "publisher-key",
                    "Publisher key",
                    WARN,
                    f"{_short(keys.KEY_FILE)} ({rec.get('keyId')}, mode {mode})",
                    "Key is readable by others; `chmod 600` it.",
                )
            return Check(
                "publisher-key",
                "Publisher key",
                OK,
                f"{rec.get('keyId')} at {_short(keys.KEY_FILE)}",
            )
        except Exception as e:  # noqa: BLE001
            return Check(
                "publisher-key",
                "Publisher key",
                FAIL,
                f"{_short(keys.KEY_FILE)}: {e}",
                "Delete and re-run `planula keygen` if the file is corrupt.",
            )
    return Check(
        "publisher-key",
        "Publisher key",
        WARN,
        "none yet",
        "Only needed to publish: `planula init` (or `planula keygen`).",
    )


def _check_catalog() -> Check:
    from . import catalog as cat
    from . import keys

    source = os.environ.get("PLANULA_CATALOG") or str(keys.DEFAULT_DIR / "catalog")
    if "://" not in source and not Path(source).exists():
        # FileNotFoundError's own text repeats the absolute path, which reads
        # badly next to the shortened one and buries the actual next step.
        return Check(
            "catalog",
            "Catalog (optional)",
            WARN,
            "not created yet",
            "`planula init` creates one; downloading works with --catalog URL.",
        )
    try:
        index = cat.load_index(source)
    except Exception as e:  # noqa: BLE001
        return Check(
            "catalog",
            "Catalog (optional)",
            WARN,
            f"{_short(source)}: {e}",
            "`planula init` creates one; downloading works with --catalog URL.",
        )
    return Check(
        "catalog",
        "Catalog (optional)",
        OK,
        f"{len(index.get('models', []))} model(s) at {_short(source)}",
    )


def _check_ports() -> Check:
    ports = {"daemon": 7337, "webseed": 7338, "web": 7339}
    busy = [f"{name}:{port}" for name, port in ports.items() if not _port_free(port)]
    if busy:
        return Check(
            "ports",
            "Default ports",
            WARN,
            "in use: " + ", ".join(busy),
            "Pass --port/--bind to choose others.",
        )
    return Check("ports", "Default ports", OK, "7337, 7338, 7339 free on 127.0.0.1")


def _check_entry_point() -> Check:
    """Run the installed console script, not this interpreter's imports.

    A package can import cleanly here and still be dead for the user: an
    undeclared module imported lazily inside `main()` (which happened once)
    passes every module check above and fails on the first command. The only
    honest check is to execute the thing the PATH resolves to.
    """
    exe = shutil.which("planula")
    if exe is None:
        # A container without the console script on PATH can still run the
        # package. Test that, and say which one answered.
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "planula", "--version"],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as e:
            return Check("cli", "CLI entry point", FAIL, f"python -m planula failed: {e}")
        lines = (proc.stdout + proc.stderr).strip().splitlines()
        last = lines[-1] if lines else "no output"
        if proc.returncode != 0 or not last.lower().startswith("planula"):
            return Check(
                "cli",
                "CLI entry point",
                FAIL,
                f"`python -m planula --version` exited {proc.returncode}: {last}",
                "The install is broken: reinstall with `uv tool install --force planula` "
                "or `pipx reinstall planula`.",
            )
        return Check(
            "cli",
            "CLI entry point",
            WARN,
            f"planula is not on PATH; `python -m planula` works ({last})",
            "Add the environment's bin directory to PATH, or call it as `python -m planula`.",
        )
    try:
        proc = subprocess.run(
            [exe, "--version"], capture_output=True, text=True, timeout=30, check=False
        )
    except (OSError, subprocess.SubprocessError) as e:
        return Check("cli", "CLI entry point", FAIL, f"cannot run {exe}: {e}", "Reinstall Planula.")
    lines = (proc.stdout + proc.stderr).strip().splitlines()
    last = lines[-1] if lines else "no output"
    if proc.returncode != 0 or not last.lower().startswith("planula"):
        return Check(
            "cli",
            "CLI entry point",
            FAIL,
            f"`{exe} --version` exited {proc.returncode}: {last}",
            "The install is broken: reinstall with `uv tool install --force planula` "
            "or `pipx reinstall planula`.",
        )
    return Check("cli", "CLI entry point", OK, last)


def _check_interface(name: str) -> Check:
    """Does the interface a user asked to bind actually exist?"""
    from . import engine

    if engine.interface_exists(name):
        return Check("interface", "Bind interface", OK, f"{name} exists")
    return Check(
        "interface",
        "Bind interface",
        FAIL,
        f"no interface named {name!r}",
        "`socket.if_nameindex()` names are what --bind-interface takes; "
        "Planula refuses to start rather than fall back to the default route.",
    )


def _egress_ip(device: str | None) -> str:
    from . import netguard

    seen = netguard.fetch("https://api.ipify.org", timeout=10, device=device).body
    return seen.decode("ascii", "replace").strip()


def _check_egress(device: str | None) -> Check:
    """Where do outbound connections actually leave from?

    Opt-in, because it contacts a public IP-echo service. Binding the socket
    to a device is the only way to make the answer mean anything: an unbound
    fetch reports the default route's address no matter what else is
    configured. So it makes both calls and compares them — one number alone
    cannot show whether the binding changed anything.
    """
    from . import netguard

    try:
        local = netguard.interface_ipv4(device) if device else None
    except (OSError, ValueError) as e:
        return Check(
            "egress",
            "Outbound egress",
            WARN,
            f"cannot bind a socket to {device}: {e}",
            "On Linux, SO_BINDTODEVICE needs CAP_NET_RAW (or root). libtorrent "
            "binding is unaffected; this check is just the proof.",
        )
    try:
        routed = _egress_ip(None)
        bound = _egress_ip(device) if device else routed
    except (OSError, ValueError) as e:
        return Check(
            "egress",
            "Outbound egress",
            WARN,
            f"could not reach the echo service: {e}",
            "The check needs internet access; skip it if this host is offline.",
        )
    if not device:
        return Check(
            "egress",
            "Outbound egress",
            OK,
            f"public IP {bound} (default route)",
            "Add --bind-interface DEVICE to see whether that device leaves from "
            "a different address.",
        )
    if bound != routed:
        return Check(
            "egress",
            "Outbound egress",
            OK,
            f"{device}: local {local or '?'}, leaves as {bound}; the default "
            f"route leaves as {routed}",
            "The two addresses differ, so this device really is the one carrying the traffic.",
        )
    return Check(
        "egress",
        "Outbound egress",
        WARN,
        f"{device}: local {local or '?'}, leaves as {bound} — the address the "
        "default route leaves from too",
        "A match proves nothing about a tunnel: this device is the default route, "
        "or it shares its NAT exit. Point --bind-interface at the tunnel (utun*, "
        "wg*) and look again; if it already is, the device is not carrying the "
        "traffic — check the tunnel is up and not split-tunnelled.",
    )


def run_checks(interface: str | None = None, egress: bool = False) -> Report:
    checks = [
        _check_python(),
        _check_module("libtorrent", "libtorrent", dist="libtorrent"),
        _check_libtorrent_v2(),
        _check_module("nacl", "PyNaCl (ed25519)", dist="pynacl"),
        _check_module("rfc8785", "RFC 8785 canonical JSON"),
        _check_module("typer", "Typer CLI"),
        _check_module("rich", "Rich terminal UI"),
        _check_entry_point(),
        _check_home(),
        _check_disk(),
        _check_hf_cache(),
        _check_publisher_key(),
        _check_catalog(),
        _check_daemon(),
        _check_ollama(),
        _check_ports(),
    ]
    if interface:
        checks.append(_check_interface(interface))
    if egress:
        checks.append(_check_egress(interface))
    return Report(checks)
