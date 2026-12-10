# Release checklist

How a commit becomes something a stranger can `pip install`. Follow it in order;
each step is independently verifiable, and the irreversible step (PyPI) is last.

Nothing here is automated on a schedule: releases are deliberate.

Version examples below use `0.2.0` as "the version you are cutting". The
repository is at `0.1.0` until the first upload; substitute your version
everywhere.

---

## 0. One-time setup (do this before the first release)

These are account and repository settings, not files. They only need doing once.

### 0.1 Claim the names

| Where | What | Notes |
|---|---|---|
| PyPI | project `planula` | Nothing is reserved until the first upload. Publish a `0.0.1` placeholder if you want the name held. |
| TestPyPI | project `planula` | Separate account, separate publisher record. |
| GitHub | `eno1dog/Planula` | Change every URL in the repo if you use a different owner. |
| GHCR | `ghcr.io/eno1dog/planula` | Created automatically on first push. |
| Domain | `planula.dev`, `planula.org` | `planula.dev` is served by Cloudflare Pages, not GitHub Pages (`scripts/deploy_site.sh`); it is referenced in the README, SECURITY.md, and CITATION.cff. |
| Email | `security@`, `conduct@` | Must actually deliver before SECURITY.md and CODE_OF_CONDUCT.md go public. A dead address is worse than none. |

### 0.2 PyPI trusted publishers

No API tokens. Trusted publishing binds an upload to a specific workflow file and
environment, and is the only way to get PEP 740 attestations.

**PyPI** → <https://pypi.org/manage/account/publishing/> → *Add a new pending
publisher*:

| Field | Value |
|---|---|
| PyPI project name | `planula` |
| Owner | `eno1dog` |
| Repository name | `planula` |
| Workflow name | `release.yml` |
| Environment name | `pypi` |

**TestPyPI** → <https://test.pypi.org/manage/account/publishing/> → same, but:

| Field | Value |
|---|---|
| Workflow name | `testpypi.yml` |
| Environment name | `testpypi` |

The four values must match character-for-character. A mismatch produces
`invalid-publisher`, which does not tell you which field is wrong.

### 0.3 GitHub environments

Repo → **Settings → Environments**:

- **`pypi`** — add yourself as a *required reviewer*, restrict deployment to tags
  matching `v*`. This is the stop button between a pushed tag and an irreversible
  upload. Approve it consciously.
- **`testpypi`** — no reviewer needed; the dry run should be frictionless.
- **`github-pages`** — restrict to `main` (created automatically by the docs
  workflow on first run).

### 0.4 Repository settings

- **Settings → General → Require contributors to sign off on web-based commits** ✅
- **Settings → Security → Private vulnerability reporting** ✅ (makes the
  "Report a vulnerability" button real; SECURITY.md alone does not)
- **Dependabot alerts** and **Dependabot security updates** ✅
- **CodeQL**: advanced setup only (the workflow file). Do not enable default
  setup at the same time — they conflict.
- **Ruleset on `main`**: require a pull request, require status checks (`lint`,
  `test`, `docs build`, `CodeQL`), block force-push, require linear history,
  dismiss stale approvals. Requiring an approval is fine even solo — approve your
  own PR explicitly.
- **DCO**: install the DCO app (<https://github.com/apps/dco>) or DCO2
  (<https://github.com/apps/dco-2>) and make its check required. The
  pre-commit hook is a local convenience, not an enforcement mechanism.
- **Topics**: `bittorrent`, `bittorrent-v2`, `bep52`, `p2p`, `model-distribution`,
  `open-weights`, `supply-chain`, `python`, `cli`, `apache-2.0`.
- Enable **Discussions** (the SUPPORT.md and issue-template links point there).

### 0.5 Replace the placeholders

Grep for `planula-ai`, `liammecklenburg`, `planula.dev`, and `<` before the first
public push:

```bash
grep -rn "planula-ai\|planula\.dev\|liammecklenburg" --include="*.md" --include="*.yml" --include="*.toml" .
```

Every hit should be a URL you actually control. `CODEOWNERS` in particular is
useless with a handle that does not exist.

---

## 1. Pre-flight (every release)

```bash
cd planula
git switch main
git pull --ff-only
git status --porcelain          # must be empty
uv sync --locked                # lockfile must be current
```

### 1.1 Bump the version in both places

```bash
# pyproject.toml:      version = "0.2.0"
# planula/__init__.py: __version__ = "0.2.0"
```

The two must agree. `scripts/check_release.py` fails if they do not, and CI runs
it on every PR.

### 1.2 Write the changelog

Move `[Unreleased]` items under a new `## [0.2.0] — YYYY-MM-DD` heading, and add
the compare links at the bottom. Keep a Changelog categories: Added, Changed,
Deprecated, Removed, Fixed, Security.

### 1.3 Run the gate locally

```bash
uv run ruff check . && uv run ruff format --check .
uv run pytest -q
uv run python scripts/check_release.py
uv build --no-sources --out-dir dist
uv run twine check --strict dist/*
```

Inspect the metadata the way PyPI will:

```bash
unzip -p dist/planula-*.whl '*/METADATA' | sed -n '1,40p'
# expect: License-Expression: Apache-2.0
#         License-File: LICENSE, NOTICE, LICENSE-CATALOG
#         Requires-Python: >=3.11,<3.14
#         Provides-Extra: dev, docs
```

Confirm `planula/webui.html` is in the wheel — it is easy to lose with a
packaging change and the failure only shows up at `planula web`:

```bash
python -m zipfile -l dist/planula-*.whl | grep webui
```

Install the wheel in a clean venv and run it:

```bash
uv venv /tmp/relcheck --python 3.13
uv pip install --python /tmp/relcheck/bin/python dist/*.whl
/tmp/relcheck/bin/planula --version
/tmp/relcheck/bin/planula doctor --json | head -20
```

### 1.4 Rehearse on TestPyPI

Run the **TestPyPI dry run** workflow manually (it no longer runs on every
push to `main`), approve nothing, then:

```bash
python -m venv /tmp/tp && /tmp/tp/bin/pip install -U pip
/tmp/tp/bin/pip install --no-deps --index-url https://test.pypi.org/simple/ planula
/tmp/tp/bin/pip install typer rich pynacl rfc8785 libtorrent
/tmp/tp/bin/planula --version      # must be the new version, not 0.0.0
/tmp/tp/bin/planula doctor
```

If this works, the only untested variable left is the PyPI publisher record.

---

## 2. Tag and release

```bash
git commit -am "release: v0.2.0"
git tag -a v0.2.0 -m "Planula 0.2.0"
git push origin main
git push origin v0.2.0
```

The `Release` workflow then:

1. verifies the tag matches `pyproject.toml`, that `CHANGELOG.md` has a section
   for it, and that the tests pass;
2. builds sdist + wheel with `SOURCE_DATE_EPOCH` pinned to the commit, and proves
   the build is reproducible by building twice and diffing;
3. installs the wheel on Linux, macOS, and Windows across Python 3.11–3.13;
4. attests build provenance with Sigstore (`actions/attest-build-provenance`);
5. **waits for your approval on the `pypi` environment**;
6. publishes with `pypa/gh-action-pypi-publish` (PEP 740 attestations are
   automatic);
7. creates the GitHub Release with generated notes and the sdist/wheel;
8. builds the standalone binaries on five runners, smoke-tests each one, and
   attaches the archives plus `SHA256SUMS.txt` and build provenance.

Watch the run, approve the environment when prompted, and do not re-run a failed
publish job blindly: PyPI is immutable, so a duplicate version must be bumped,
not retried.

---

## 3. Post-release verification

Verify the published artifact, not your local build.

```bash
curl -s https://pypi.org/pypi/planula/json \
  | jq '.info.version, .info.license_expression, .info.requires_python'

# PEP 740: the publisher identity should be this repo, release.yml, environment pypi
curl -s "https://pypi.org/integrity/planula/0.2.0/planula-0.2.0-py3-none-any.whl/provenance" | jq .

# GitHub attestation (for the release asset)
gh attestation verify dist/planula-0.2.0-py3-none-any.whl --repo eno1dog/Planula

# the real test
uv tool install --force planula && planula --version && planula doctor
```

Then:

- [ ] PyPI page renders the README, license, and classifiers correctly
- [ ] `pip install planula` works on a machine that has never seen the project
- [ ] Container image published for `linux/amd64` and `linux/arm64`
      (`docker run --rm ghcr.io/eno1dog/planula:0.2.0 --version`)
- [ ] Docs deployed and the version in the docs matches the release
- [ ] GitHub Release has the sdist, wheel, five `planula-v*` archives, and
      `SHA256SUMS.txt`
- [ ] Scorecard run is green (or the drop is understood)

---

## 4. Distribution channels (as they come online)

### 4.1 Homebrew

```bash
brew tap-new eno1dog/tap
cp packaging/homebrew/planula.rb "$(brew --repository eno1dog/tap)/Formula/"
# url is already the GitHub Release sdist; fill its digest:
shasum -a 256 dist/planula-0.2.0.tar.gz
# also bump the libtorrent/pydantic-core/cffi wheel URLs and the pure-Python
# resources (brew update-python-resources planula --ignore-errors in the tap).
brew install --build-from-source eno1dog/tap/planula
brew test eno1dog/tap/planula
brew audit --strict eno1dog/tap/planula
```

The tap's generated `brew test-bot` workflow is the real gate: it runs on the
tap's PRs and on the hosted macOS images separately, which matters because the
libtorrent wheel is `macosx_15_0` only — macOS 14 cannot even install it.

Three things that break the formula if you "clean it up":

- Install steps run under Homebrew's sandbox, which hides `HOMEBREW_LOCKS`.
  Never call `resource(...).fetch` inside `install`: the download lock fails
  with `Errno::EEXIST ... dir_s_mkdir .../locks`. Resources are fetched before
  install, so `cached_download` is enough.
- pip rejects Homebrew's `<sha256>--name-version.whl` cache names, and Homebrew
  extracts a `.whl` resource to a directory. Copy the cached wheel under its
  real filename and hand pip that path.
- PyNaCl must build against Homebrew's `libsodium` (`SODIUM_INSTALL=system`),
  or `brew audit --strict` fails for the undeclared dependency.

### 4.2 Release binaries

`packaging/pyinstaller/planula.spec` builds a one-file binary per platform. The
matrix lives in `packaging/pyinstaller/README.md`; `release.yml` builds and
attaches them automatically. Binaries are a convenience, not the primary channel
— PyPI is.

### 4.3 Docker

The `Container` workflow publishes on tag and on `main`. Multi-arch manifest,
SBOM, and provenance are built in. Verify the digest is the one you expect
before announcing.

### 4.4 Catalog data mirror

The catalog is static files. Mirror it to R2/S3 or any host:

```bash
# rclone (works with R2, S3, B2, and any S3-compatible store)
rclone sync ./catalog r2:planula-catalog --checksum --progress

# or plain rsync over SSH
rsync -av --delete ./catalog/ seedbox:/srv/planula/catalog/
```

Then point clients at it: `planula get org/model --catalog https://cdn.example.com/catalog/`.
The catalog is discovery only; every manifest inside it still verifies on its
own signature.

---

## 5. If something goes wrong

| Symptom | Do this |
|---|---|
| Bad release published | **Yank** it on PyPI (Manage → Releases → Yank). Do not delete; yanked versions stay resolvable for pinned users. Then release a patch. |
| `invalid-publisher` | Compare owner / repo / workflow filename / environment against the PyPI record, character for character. The workflow file must be `release.yml`, not a reusable workflow. |
| `400 File already exists` | The version is taken. Bump the version; never `--skip-existing` on PyPI. |
| Wheel installs but `planula web` 500s | `webui.html` missing from the wheel. Fix `[tool.hatch.build.targets.wheel]` and re-release. |
| Docs deploy 404s | Settings → Pages → Source must be **GitHub Actions**; `github-pages` environment must allow `main`. |
| Container smoke test fails on arm64 | libtorrent wheel missing for that platform. Check the resolver output before assuming the Dockerfile is wrong. |

---

## 6. Legal / launch checklist (before announcing widely)

- [ ] DMCA agent designated and registered (copyright.gov, renew every 3 years)
- [ ] Site pages: Terms, Privacy, Listing Policy, Takedown, Revocations
- [ ] Repeat-infringer / submission-ban policy
- [ ] Final trademark screen for "Planula" in your jurisdiction
- [ ] `security@` and `conduct@` mailboxes tested from an external address
- [ ] Catalog seeded with a small, well-seeded set (50 popular quants beats
      25,000 dead torrents)
- [ ] A seedbox running `planula seed` under systemd, and an R2 webseed floor
- [ ] Launch post drafted for r/LocalLLaMA and Show HN; submit the torrents to
      the existing directories for cross-discovery
