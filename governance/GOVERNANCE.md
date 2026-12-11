# Governance

Planula is a small, deliberately narrow project. This document says who decides
what, so that contributors and downstream packagers know what to expect. It is
intentionally lightweight and will grow only when there are more maintainers.

## Principles

1. **The trust model is not negotiable.** Signed manifests are the root of
   trust; the catalog, tracker, and webseeds are discovery and bandwidth only.
   No feature may make a download "verified" on the strength of where it came
   from.
2. **Seeding stays on by default.** The growth loop is the product.
3. **Open weights only.** The license gate is part of the protocol, not a
   policy preference.
4. **No telemetry.** Planula does not phone home, and pull requests that add
   analytics are rejected.
5. **Boring infrastructure.** A single process, a directory of JSON, and
   standard BitTorrent. Anything that requires a new server to be trusted is
   suspect.

## Roles

| Role | Who | Powers |
|---|---|---|
| **Maintainer** | listed in [MAINTAINERS.md](MAINTAINERS.md) | merge to `main`, cut releases, manage PyPI/GHCR, appoint maintainers, final call on disputes |
| **Reviewer** | anyone the maintainers invite on a PR | approving reviews; no merge rights |
| **Contributor** | anyone | issues, PRs under the DCO, catalog submissions |

Maintainers are added by unanimous agreement of the current maintainers, based
on a sustained history of good contributions and sound judgement on the trust
model. A maintainer who becomes inactive for 12 months may be moved to
*maintainer emeritus* by the others.

## How decisions are made

- **Routine changes** (bug fixes, docs, tests, packaging): one maintainer
  approval, then merge.
- **Manifest schema, trust model, or on-disk layout changes**: an issue or
  discussion first, open for at least 7 days, then maintainer consensus. These
  affect every published catalog and every pinned key, so they get a wider
  review.
- **Disagreements**: the maintainers discuss on the issue. If consensus fails,
  the maintainer who owns the area decides and writes down the rationale. There
  is no voting body and no foundation.
- **Adding a runtime dependency**: needs a justification in the PR (what it
  buys, its license, its maintenance health). Prefer the standard library.

Anything not written down here is a judgement call by the maintainers, made in
public on the issue tracker.

## Releases

Semantic versioning. Pre-1.0, a minor bump may carry a breaking manifest schema
change if it is documented in `CHANGELOG.md` and the migration is mechanical.
Releases are cut from `main` by pushing a `vX.Y.Z` tag; see
[RELEASE-CHECKLIST.md](RELEASE-CHECKLIST.md). Only maintainers can push tags or
approve the PyPI environment.

## Security and conduct

- Vulnerabilities: [SECURITY.md](../SECURITY.md). Reports are handled privately by
  the maintainers; the reporter is credited unless they opt out.
- Behaviour: [CODE_OF_CONDUCT.md](../CODE_OF_CONDUCT.md). Enforcement decisions are
  made by the maintainers, without the accused present.

## Trademark and name

The Apache-2.0 license grants copyright and patent rights, not trademark
rights. You may fork Planula, rebrand it, and distribute it commercially; please
do not present a fork as the official Planula project or imply endorsement. The
name and logo are used by the project itself.

## Changing this document

Open a PR. Governance changes need the same 7-day discussion window as
trust-model changes.
