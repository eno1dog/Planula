# Standalone binaries

A one-file `planula` binary per platform, attached to each GitHub Release. This
is for users who want no Python at all; PyPI remains the primary channel.

## Build locally

```bash
uv sync --locked --no-dev
uv pip install pyinstaller
uv run pyinstaller packaging/pyinstaller/planula.spec --distpath dist/bin --clean
./dist/bin/planula --version
./dist/bin/planula doctor
```

## Build matrix

PyInstaller does not cross-compile. Each row must run on its own runner; this is
the matrix in `.github/workflows/release.yml`.

| Asset | Runner | Python | Notes |
|---|---|---|---|
| `planula-v<version>-linux-x86_64.zip` | `ubuntu-22.04` | 3.13 | glibc 2.35+; the oldest runner keeps the floor low |
| `planula-v<version>-linux-arm64.zip` | `ubuntu-22.04-arm` | 3.13 | native ARM runner, no QEMU |
| `planula-v<version>-macos-arm64.zip` | `macos-15` | 3.13 | PyInstaller ad-hoc signs the binary; the wheel is `macosx_15_0`, so 14 cannot install it |
| `planula-v<version>-macos-x86_64.zip` | `macos-15-intel` | 3.13 | Intel runner; there is no `macos-14` label any more |
| `planula-v<version>-windows-x86_64.zip` | `windows-latest` | 3.13 | archive wraps a `planula/` directory for Scoop/WinGet |

Known limits:

- libtorrent must have a wheel for the runner's Python; the spec collects its
  shared libraries with `collect_dynamic_libs`, which fails loudly if the wheel
  is missing.
- macOS Gatekeeper: an unsigned binary downloaded from the internet needs
  `xattr -d com.apple.quarantine ./planula`. Notarisation needs an Apple
  Developer account; until then, document the workaround rather than shipping a
  binary that silently refuses to run.
- The binary is not bit-reproducible; the release publishes `SHA256SUMS.txt`
  and a build-provenance attestation next to the archives.

## Release workflow

`release.yml` builds these after the tag is verified and the release exists.
Each platform job runs `planula --version` against the frozen binary before it
uploads, and the `release-assets` job attaches the zips, `SHA256SUMS.txt`, and
`attest-build-provenance` to the GitHub Release. There is no separate
`release: published` workflow: releases created with `GITHUB_TOKEN` do not
trigger other workflows.
