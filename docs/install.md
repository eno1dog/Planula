# Install

Planula is a Python package. It needs Python 3.11–3.13 and a platform with a
`libtorrent` wheel. There is no compiler step on supported platforms.

## From source

`0.1.0` is not on PyPI yet, so this is the channel that works today. Install
straight from the repository with [uv](https://docs.astral.sh/uv/):

```bash
uv tool install git+https://github.com/eno1dog/Planula
planula doctor
```

`uv` builds the package in an isolated environment and puts `planula` on your
PATH, so there is no clone and no virtualenv to activate. Upgrade with
`uv tool install --force git+https://github.com/eno1dog/Planula`.

To work on the code instead (tests, docs site), take a checkout:

```bash
git clone https://github.com/eno1dog/Planula
cd Planula
uv sync --locked
uv run planula doctor
```

## Requirements

| | |
|---|---|
| Python | 3.11, 3.12, or 3.13. **3.14+ is not supported yet** — libtorrent does not publish cp314 wheels, so the install would fail confusingly. |
| OS | Linux x86_64 / aarch64, macOS 15+ (arm64 or x86_64), Windows x86 / x86_64 |
| Disk | Model-dependent. `planula doctor` warns below 5 GB free. |
| Network | Outbound TCP/UDP for DHT and peers; outbound HTTPS for catalogs and webseeds |

Windows arm64, Linux armv7, and FreeBSD have no libtorrent wheels. They are not
supported, and the packager will not pretend otherwise.

!!! note "These three need 0.1.0 on PyPI"
    There is nothing on PyPI yet, so `uv tool install planula`, `pipx install planula`
    and `pip install planula` fail today. Use the source install above until the first
    upload lands; the sections below are what those commands become.

## uv

```bash
uv tool install planula
planula doctor
```

Upgrade later with `uv tool upgrade planula`, or
`uv tool install --force planula`.

## pipx

```bash
pipx install planula
planula doctor
```

## pip

```bash
python -m venv ~/.venvs/planula
~/.venvs/planula/bin/pip install planula
~/.venvs/planula/bin/planula doctor
```

Prefer a virtual environment. A system `pip install` works but fights your
distribution's packaging.

## Docker

!!! note "The image is built on the first tagged release"
    Until then, build it from a checkout: `docker build -t planula .` then
    `docker run --rm -it -v planula-data:/data planula --help`.

```bash
docker run --rm -it \
  -v planula-data:/data \
  -v "$PWD:/models" \
  ghcr.io/eno1dog/planula:latest --help
```

`/data` holds keys, downloads, the HF cache, and fastresume; mount it or lose
state between runs. For a long-lived node, use the compose file in
[self-hosting](self-hosting.md).

## Homebrew (macOS)

```bash
brew tap eno1dog/tap
brew install planula
```

The tap is populated at the first tagged release; until then this fails at
`brew tap`. The formula installs into its own virtualenv and pins CPython 3.13 plus the
`libtorrent` macOS wheel. It runs `planula doctor` as its test, so a platform
where the engine cannot load fails at brew time rather than at first download.
Linux users should use `uv`, `pipx`, or the container; the tap is macOS-only.

## Release binary

!!! note "After the first tag"
    There is no release yet, so there is nothing to download. From a checkout,
    `uv run planula …` is the equivalent.

Each GitHub Release carries standalone archives for Linux x86_64/arm64, macOS
arm64/x86_64, and Windows x86_64, plus `SHA256SUMS.txt`. These embed Python, so
no interpreter is needed. Every binary is smoke-tested before upload: its
version plus local and `hf://` verification against a synthetic signed pack
(`scripts/verify_smoke.py`).

### One-line install

```bash
curl -fsSL https://planula.dev/install.sh | sh
```

The script detects the OS and architecture, resolves the latest release (or the
tag given to `--version`), downloads the archive and `SHA256SUMS.txt`, and
refuses to install unless the digest matches. It installs to
`$HOME/.local/bin/planula` as an atomic rename, never runs `sudo`, never edits
your shell profile, and removes its temporary directory on exit. To pass
options through a pipe, use `sh -s --`:

```bash
curl -fsSL https://planula.dev/install.sh | sh -s -- --version v0.1.0
# or, from a checkout: sh web/install.sh --dest ~/bin
```

| Option | Meaning |
|---|---|
| `--version TAG` | Install a specific release tag (default: latest). |
| `--dest DIR` | Install directory (default `$HOME/.local/bin`). |
| `--attestation` | Require `gh attestation verify` to succeed; no `gh` is an error. |
| `--no-attestation` | Skip the provenance check. |
| `-h`, `--help` | Show usage. |

`PLANULA_INSTALL_DIR` changes the default destination and
`PLANULA_RELEASE_BASE_URL` points the script at a mirror; a non-default base
prints a warning on stderr so a redirected install is not silent.

What the checksum does and does not prove: the archive and `SHA256SUMS.txt` are
fetched from the same release, so the digest catches a truncated download, a
corrupt mirror, or a swapped asset; it does not by itself prove who produced the
release. When `gh` is installed, authenticated, and has `attestation verify`,
the script also runs `gh attestation verify <archive> --repo eno1dog/Planula`,
which checks the build-provenance attestation against the repository's release
workflow. A failed attestation refuses the install; a missing or unauthenticated
`gh` is reported as `skipped` unless `--attestation` was passed. The script
itself is fetched over TLS from `planula.dev` and trusts that host and your
system's trust store — read it first if you would rather not pipe to `sh`.

### Manual download

```bash
# pick the archive for your platform, e.g.
#   planula-v0.1.0-linux-x86_64.zip
unzip planula-v0.1.0-linux-x86_64.zip
./planula/planula doctor
```

Verify the download before running it:

```bash
# Linux
sha256sum -c SHA256SUMS.txt --ignore-missing
# macOS (there is no sha256sum)
shasum -a 256 -c SHA256SUMS.txt --ignore-missing

gh attestation verify planula-v0.1.0-linux-x86_64.zip --repo eno1dog/Planula
```

On macOS, an unsigned binary downloaded from the internet needs
`xattr -d com.apple.quarantine ./planula`.

## Channels we do not ship

There is no `.deb`, `.rpm`, AUR package, Scoop manifest, WinGet manifest, or
Nix flake yet. If you want one, the release archives under
[release binary](#release-binary) are the input, and a package that simply
wraps them is welcome — open an issue first so the name and version scheme stay
consistent. Do not publish a channel that claims to be official unless this
repository points at it.

## Verify the install

```bash
planula --version
planula doctor
```

`doctor` checks the Python version, libtorrent (including v2 support), PyNaCl,
RFC 8785, disk space, the HF cache location and whether it is on the same
filesystem as `PLANULA_HOME` (hardlinks vs copies), your publisher key, a catalog,
a running daemon, Ollama, and the default ports.

Exit code `0` means nothing is broken. Warnings are optional pieces — a missing
daemon or no catalog is normal on a fresh install.

## Where state lives

| Path | Contents | Override |
|---|---|---|
| `~/.planula/` | keys, catalog, downloads, torrent cache, TOFU pins | `PLANULA_HOME` |
| `~/.planula/keys/publisher.json` | your Ed25519 secret key (mode `600`) | `PLANULA_HOME` |
| `~/.planula/known_publishers.json` | pinned publisher keys (TOFU) | `PLANULA_HOME` |
| `~/.planula/revocations.json` | revocations already seen, per catalog; deleting it forgets them | `PLANULA_HOME` |
| `~/.planula/catalog/` | a local catalog, if you keep one | `PLANULA_CATALOG` |
| `~/.planula/downloads/` | default `planula get` destination | `--dest` |
| `~/.cache/huggingface/hub/` | HF cache landing zone | `HF_HOME` |
| `~/.planula/resume/` | fastresume data | — |
| `~/.planula/web.token`, `daemon.token` | write tokens (mode `600`), created on first use and reused across restarts | `--token`, `--no-token` (web) |

Put `PLANULA_HOME` and the HF cache on the same filesystem if you want the
zero-copy hardlink landing; otherwise Planula copies and `doctor` warns.

## Verifying a release artifact

Releases are built in CI, attested, and published with trusted publishing.
Both commands below need a published release; the URLs 404 until then.

```bash
# PyPI publish attestation (PEP 740), no auth needed
curl -s "https://pypi.org/integrity/planula/0.1.0/planula-0.1.0-py3-none-any.whl/provenance" | jq .

# GitHub build provenance for a release asset
gh attestation verify planula-0.1.0-py3-none-any.whl --repo eno1dog/Planula
```

The provenance should name this repository, `.github/workflows/release.yml`, and
environment `pypi`. If it names anything else, stop.

## Uninstall

```bash
uv tool uninstall planula     # or: pipx uninstall planula
rm -rf ~/.planula             # state: keys, catalog, downloads, pins
```

`~/.planula/keys/publisher.json` is not recoverable. If you published models
with that key, export it before deleting anything.
