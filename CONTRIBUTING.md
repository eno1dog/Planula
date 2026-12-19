# Contributing to Planula

Thanks for helping. Planula is a small project with a sharp trust model, so the
most valuable contributions are usually **correctness** (torrents, verification,
landing) and **distribution reach** (docs, packaging, platform support) rather
than new surface area.

By participating you agree to the [Code of Conduct](CODE_OF_CONDUCT.md).

## Ways to help that don't require code

- **Seed a model.** Run `planula get org/model` and leave it seeding. That is
  the entire growth loop.
- **Endorse what you actually ran.** `planula endorse` binds your verdict to a
  specific revision and check digest. It is the "is this good" layer.
- **Self-host a mirror.** Run `planula web` and share the catalog URL.
- **Report a bad manifest** to the catalog operator; report a *code* bug here.
- **Improve the docs** — especially install notes for your platform.

## Development setup

Requirements: Python 3.13 (pinned in `.python-version`) and [`uv`](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/eno1dog/Planula
cd planula
uv sync                       # creates .venv, installs dev + runtime deps
uv run planula --help
uv run pytest                 # unit suite (network-marked tests are excluded)
```

`libtorrent` ships binary wheels for CPython 3.11–3.13 on Linux, macOS, and
Windows. If `uv sync` fails on your platform, that is a packaging bug worth an
issue — include `python -V`, OS/arch, and the resolver output.

### Useful commands

| Command | What it does |
|---|---|
| `uv run pytest -q` | Unit suite (network-marked tests are excluded by default) |
| `uv run pytest tests/test_manifest.py -q` | One module |
| `uv run ruff check .` | Lint |
| `uv run ruff format --check .` | Format check |
| `uv run planula --help` | CLI smoke test |
| `uv build` | Build sdist + wheel into `dist/` |
| `uv run python scripts/check_release.py` | Verify version/tag/docs consistency |
| `uv run python scripts/verify_smoke.py --module` | Smoke-test local and `hf://` verification without relying on libtorrent |

Tests that transfer bytes bind `127.0.0.1` on ephemeral ports. A test that needs
real trackers or third-party webseeds must be marked `network`; those are never
run unattended and never in CI.

### Repository layout

```
planula/            the package (CLI, torrent, engine, manifest, catalog, web)
tests/              pytest suite; fixtures build small synthetic models
docs/               MkDocs site (user docs) + docs/reference (research set)
packaging/          Docker, Homebrew, systemd, Caddy, desktop entry
scripts/            release + maintenance helpers
catalog/            (optional) a catalog you serve locally; git-ignored content
```

Never commit model weights or `.torrent` payloads. `.gitignore` blocks
`*.gguf`, `*.safetensors`, `downloads/`, and `*.planula/`.

## Making a change

1. **Open an issue first** for anything larger than a bug fix or a docs typo.
   The trust model and manifest schema are hard to change once published; a
   five-minute conversation saves a rewrite.
2. **Branch** from `main`: `git switch -c fix/torrent-piece-size`.
3. **Keep commits focused.** Conventional-commit subjects help the changelog:
   `feat:`, `fix:`, `docs:`, `test:`, `refactor:`, `perf:`, `build:`, `ci:`,
   `chore:`. A body explaining *why* is more useful than a long *what*.
4. **Add a test** for behaviour changes. Bug fixes should fail before the fix
   and pass after. If a test cannot be written (hardware, network), say so in
   the PR and describe the manual check.
5. **Update the docs** if you changed a flag, a path, an env var, or the
   manifest schema. `docs/reference/` is the design record; `docs/*.md` is the
   user-facing site.
6. **Run `uv run pytest` and `uv run ruff check .`** before pushing.
7. **Open a PR** using the template. Describe the user-visible effect and the
   risk. Link the issue.

### What gets a PR merged quickly

- It is small and does one thing.
- It has a test that would have caught the bug.
- It does not weaken a verification check, and it does not turn a `skip` into a
  pass.
- It keeps `planula get` working with `--no-seed`, `--json`, and the daemon path.
- It works on Linux and macOS at minimum; Windows if you can.

### What will be rejected

- Adding telemetry, analytics, or a phone-home call of any kind.
- Making seeding opt-out by default (the growth loop depends on it).
- Trusting the catalog, a tracker, or a webseed for anything a signature can
  prove.
- Vendoring model weights or binaries into the repo.
- A new runtime dependency without a clear justification and license check.

## Developer Certificate of Origin (DCO)

Planula uses the **DCO, not a CLA**. This keeps contributions simple and keeps
the project Apache-2.0 without a rights-assignment step.

Every commit must be signed off:

```bash
git commit -s -m "fix: reject overlapping safetensors regions"
```

This appends:

```
Signed-off-by: Your Name <you@example.com>
```

By signing off you certify the [Developer Certificate of Origin v1.1](https://developercertificate.org/):
that you wrote the change or have the right to submit it under the project's
license. CI checks for the trailer on every commit in a PR.

Configure it once:

```bash
git config --global format.signoff true
```

## Publishing models to a catalog

Model publishing is a **data** contribution, not a code change:

```bash
planula keygen
planula pack ./my-model --name org/model --license Apache-2.0 \
    --webseed https://cdn.example.com/models/
planula catalog add org__model.planula --catalog ./catalog
planula catalog verify ./catalog          # must exit 0
```

To land it in a shared catalog, open a PR that adds:

```
catalog/manifests/<org>__<model>.json
catalog/torrents/<org>__<model>.torrent
catalog/verifications/<org>__<model>.json   (if present)
```

and the corresponding `index.json` entry. CI runs `planula catalog verify
./catalog`, which checks signatures, licenses, revocations, payload paths,
format sanity, the torrent btih, and the webseed range probe. A PR that fails
that gate cannot be merged — that is the whole moderation model.

Rules for entries:

- The payload must be redistributable. Apache-2.0, MIT, BSD, CC-BY, CC0, and
  the permissive OpenRAIL variants are allowlisted. Llama/Gemma/Qwen community
  licenses require `--allow-restricted` and the license + NOTICE files inside
  the payload.
- One torrent per canonical release. Do not re-pack the same bytes under a new
  name; duplicate swarms fragment the bandwidth that makes this work.
- `org` in `org/name` must match the publisher key you control. Key rotation is
  announced in the PR that changes it.
- No gated-repo content, no private weights, no scraped datasets.

## Release process

Maintainers only; see `governance/RELEASE-CHECKLIST.md`. Short version: bump
`version` in `pyproject.toml` and `planula/__init__.py`, update `CHANGELOG.md`,
tag `vX.Y.Z`, push the tag. CI builds, attests, publishes to PyPI, and cuts the
GitHub Release.

## Getting unstuck

- `docs/` covers install, usage, self-hosting, and the trust model.
- `docs/reference/` has the deep research: BitTorrent v2 internals, manifest
  design, tracker/DHT notes, legal analysis, seeding economics.
- Open a discussion or an issue with the `question` label.
