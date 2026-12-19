# Contributing

The full process is in
[CONTRIBUTING.md](https://github.com/eno1dog/Planula/blob/main/CONTRIBUTING.md).
This page is the short version for people who are already in the repository.

## Setup

```bash
git clone https://github.com/eno1dog/Planula
cd planula
uv sync --locked
uv run planula --help
```

`uv sync` installs the dev dependency group. Never hand-edit `uv.lock`: change
`pyproject.toml`, run `uv lock`, and commit the result.

Python 3.11 through 3.13 are supported. Do not add a runtime dependency without
an issue first; the standard library is usually enough.

## Before a pull request

```bash
uv run ruff format .
uv run ruff check .
uv run pytest
uv run python scripts/verify_smoke.py --module
```

Some tests transfer bytes over loopback. Tests marked `network` reach public
trackers or third-party webseeds and must not be run unattended:

```bash
uv run pytest -m "not network"
```

A bug fix needs a test that failed before the fix. A new verification check
needs a test that shows it fails closed. Do not turn a `skip` into a pass.

## Commit sign-off

Every commit needs a `Signed-off-by:` trailer. That is the Developer Certificate
of Origin, not a copyright assignment.

```bash
git commit -s -m "fix(manifest): reject empty path components"
```

Forgot one?

```bash
git commit --amend -s --no-edit
git rebase --signoff origin/main
```

## Security-sensitive files

`planula/manifest.py`, `planula/keys.py`, `planula/checks.py`,
`planula/catalog.py`, and `planula/web.py` get extra review. In a PR touching
them, describe the failure modes you handled, not just the feature.

- Paths must reject `..`, absolute paths, NUL bytes, and symlinks that escape
  the download root.
- Any fetch of a URL must use the existing SSRF filtering unless the user
  explicitly opted out.
- Canonicalisation stays RFC 8785 (JCS). Do not hand-roll JSON ordering.

## Catalog entries

A catalog PR contains one model, a manifest, a `.torrent`, and a verification
report. Requirements:

- `planula catalog verify ./catalog` passes;
- the `--webseed` URL resolves and answers Range requests at review time;
- the weights' SPDX id is accurate, or the entry uses `--allow-restricted` with
  the license files inside the payload;
- the source points at the upstream artifact, not a mirror you control;
- you have the right to publish the metadata under CC0-1.0.

## AI-assisted contributions

Allowed. Two rules: you are the author of record and can answer review
questions about the code, and you disclose the tool in the PR description.
"The model wrote it" is not an answer to "why is this safe?"

## Conduct and security

By participating you agree to the
[Code of Conduct](https://github.com/eno1dog/Planula/blob/main/CODE_OF_CONDUCT.md).
Security reports go through
[private reporting](https://github.com/eno1dog/Planula/security/advisories/new),
never a public issue.
