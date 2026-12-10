## What this changes

<!-- One paragraph. Link the issue: "Closes #123". -->

## Why

<!-- The problem or failure mode. If this is a bug fix, what broke? -->

## How to verify

<!-- Commands a reviewer can run. A test name beats a description. -->

```bash
uv run pytest tests/test_<area>.py -vv
```

## Checklist

- [ ] Tests added or updated (a bug fix has a test that failed before the fix)
- [ ] `uv run ruff format . && uv run ruff check .` pass
- [ ] `uv run python scripts/check_release.py` passes if version/metadata changed
- [ ] Docs updated if behaviour changed (`docs/` and CLI `--help`)
- [ ] `uv.lock` regenerated with `uv lock` if dependencies changed (not hand-edited)
- [ ] Manifest/format changes include a migration note and a format version bump
- [ ] Verification checks still fail closed — no `skip` turned into a pass
- [ ] Commits are signed off (`git commit -s`); the DCO check must pass
- [ ] AI assistance disclosed below, if any

## AI assistance

<!-- "None", or e.g. "Claude wrote the GGUF header parser; I reviewed it and added tests."
     Required for changes under planula/manifest.py, keys.py, checks.py, catalog.py, or web.py. -->

## For catalog PRs only

- [ ] One model per PR
- [ ] `planula catalog verify ./catalog` passes
- [ ] `--webseed` URL resolves and answers HTTP Range requests at review time
- [ ] Weights license recorded as an SPDX identifier (or `--allow-restricted` with
      LICENSE + NOTICE files inside the payload)
- [ ] I have the right to publish this metadata under CC0-1.0
- [ ] This is a new canonical release, not a re-pack of bytes already in a swarm
