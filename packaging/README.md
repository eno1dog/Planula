# Packaging

Everything needed to ship Planula outside PyPI. PyPI is the primary channel;
these are the convenience paths.

| Directory | What | Used by |
|---|---|---|
| `homebrew/planula.rb` | Formula for a `eno1dog/tap` tap | `brew install eno1dog/tap/planula` |
| `systemd/` | Unit files for daemon, web node, webseed, and a per-torrent seeder template | Self-hosted Linux boxes |
| `Caddyfile` | Reverse proxy with TLS for `planula web` | Public nodes |
| `pyinstaller/` | One-file binary spec + build notes | GitHub Release assets |
| `planula-web.desktop` | Desktop launcher for a local node | Linux desktops |

## Rules

- Nothing here may contain a secret. Tokens come from environment files or
  `--token` at runtime.
- Units bind control APIs to `127.0.0.1`. Peer and webseed ports are the only
  ones that should face the network.
- When you change a CLI flag, update these files in the same PR. They are not
  covered by tests, so drift is silent.
- The Homebrew formula must not fetch inside `install` (Homebrew's sandbox hides
  `HOMEBREW_LOCKS`) and must copy cached wheels under their real filenames. The
  three known traps are listed in `../governance/RELEASE-CHECKLIST.md` §4.1.
