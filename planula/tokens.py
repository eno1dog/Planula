"""Local bearer tokens for the web UI and daemon control API.

Both servers keep their token in `$PLANULA_HOME` with mode 0600 so a restart
does not invalidate the one the operator already pasted into a browser, and so
a second process can find it without the token being passed on a command line
(where `ps` would show it).
"""

from __future__ import annotations

import os
import secrets
import stat
import sys
from pathlib import Path

WEB_TOKEN = "web.token"
DAEMON_TOKEN = "daemon.token"


class TokenError(Exception):
    """A token file exists but cannot be trusted or read."""


def home() -> Path:
    return Path(os.environ.get("PLANULA_HOME", str(Path.home() / ".planula")))


def path(name: str) -> Path:
    return home() / name


def read(name: str) -> str | None:
    """Read a token, tightening a group/world-readable file to 0600 first.

    A token another local user can read is not a secret, but refusing to start
    is worse than fixing the mode and saying so: the node must come up, and the
    stderr line is how the operator learns the perms slipped.
    """
    p = path(name)
    try:
        value = p.read_text().strip() or None
    except FileNotFoundError:
        return None
    except OSError as e:
        # "Unreadable" is not "absent". Collapsing the two turned an EACCES'd
        # token file into a node that authenticated nothing, which is the one
        # failure this file exists to prevent. Callers surface this as a
        # refusal to start.
        raise TokenError(
            f"cannot read token {p}: {e} — fix its mode/ownership, or delete it "
            "deliberately to mint a new one"
        ) from e
    if value is None:
        return None
    try:
        mode = stat.S_IMODE(p.stat().st_mode)
    except OSError:
        return value
    if mode & 0o077:
        # A token readable by the group or the world is not a secret. Fix it and
        # say so rather than refusing to start: the operator needs the node up,
        # and a loud line in the log is how they find out the file perms slipped.
        try:
            os.chmod(p, 0o600)
            print(
                f"planula: {p} was mode {mode:o}; tightened to 600 "
                "(a write token must not be group/world readable)",
                file=sys.stderr,
                flush=True,
            )
        except OSError as e:  # pragma: no cover - read-only home
            print(f"planula: cannot tighten {p} ({e}); treat the token as exposed", file=sys.stderr)
    return value


def ensure(name: str, min_bytes: int = 18) -> str:
    """Return the stored token, creating one on first use.

    Creation is ``O_EXCL``: when two processes start at once exactly one wins,
    and the loser re-reads the winner's token. Overwriting would leave whichever
    browser or CLI already copied the first token with a credential the server
    no longer accepts. An existing file is read through :func:`read`, so a
    0644 token is tightened to 0600 before this process starts trusting it.
    """
    p = path(name)
    for _attempt in range(4):
        existing = read(name)
        if existing:
            return existing
        if p.exists():
            # Zero-length or whitespace-only: O_EXCL will fail forever, so the
            # loop used to spin and then raise a RuntimeError about ownership.
            # Say what is wrong instead of letting a corrupt file wedge start.
            raise TokenError(
                f"token file {p} is empty — delete it to mint a new token, then "
                "update anything that already copied the old one"
            )
        p.parent.mkdir(parents=True, exist_ok=True)
        token = secrets.token_urlsafe(min_bytes)
        try:
            fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            continue
        try:
            # The mode passed to open() is filtered through umask; force 0600 so
            # an unusual umask cannot create a token another user can read.
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(token + "\n")
                f.flush()
                os.fsync(f.fileno())
        except BaseException:
            try:
                p.unlink()
            except OSError:
                pass
            raise
        return token
    raise RuntimeError(f"could not create a write token at {p} — check ownership and mode")
