# Roadmap

Direction, not a promise. Ordering changes; the [issue tracker](https://github.com/eno1dog/Planula/issues)
is the live version of this page. `good first issue` items are pulled from here.

## Now — distribution readiness

- [x] Signed manifests, TOFU pinning, revocation, endorsements
- [x] v2 hybrid torrents, deterministic infohash, per-block verification
- [x] HF-cache landing, Ollama import, llama.cpp / LM Studio hints
- [x] Daemon, fastresume, webseed floor, catalog + web UI
- [x] PyPI packaging, containers, docs site, release automation
- [ ] First public release (`v0.1.0`) and PyPI trusted publisher
- [ ] Homebrew tap + release binaries
- [ ] OpenSSF Best Practices passing badge

## Next — making it usable for everyone

- [ ] `planula search` and `planula list` over a catalog (today: `catalog add`,
      `verify`, `get org/model`, and the web UI)
- [ ] Windows end-to-end test in CI (currently best-effort)
- [ ] HTTP/UDP tracker (`planula tracker`) so a swarm does not depend on public
      trackers
- [ ] Seed-health display from live tracker scrapes, with an "at-risk" view
- [ ] `planula get --sequential` for sharded safetensors
- [ ] Catalog mirror tooling: `planula catalog mirror <url> <dir>` with signature
      and index-diff checks
- [ ] One-command VPS deploy (compose file is there; needs a documented path)
- [ ] Manifest interop with Model Torrent / unmuzzle index formats
- [ ] Docs toolchain: MkDocs Material reaches end of life on 2027-05-05 and
      Zensical is its successor. Review the migration a release or two before
      that, not after.

## Later — making it a network

- [ ] Multiple independent catalogs, with a trust policy for "which catalogs do
      I follow" and key pinning per catalog
- [ ] Federation: one manifest, many catalogs, no divergence
- [ ] Delta updates between model revisions
- [ ] 1.0: freeze the manifest format with a compatibility guarantee
- [ ] Seeding leaderboards / seed credits (only if it can be done without
      tracking users)

## Explicit non-goals

Saying no is part of the design.

- **No central server we operate.** Planula must work if this project's domain
  disappears. Self-hosting is the primary deployment mode, not a fallback.
- **No DRM, license enforcement, or usage telemetry.** Licenses are metadata.
- **No model hosting.** We distribute pointers, torrents, and manifests.
- **No accounts.** Not for the CLI, not for the catalog.
- **No blockchain or tokens.**
- **No inference runtime.** Planula lands models in Ollama, LM Studio,
  llama.cpp, and transformers; it does not run them.
- **Not a general-purpose torrent client.** No GUI, RSS, scheduler, or media
  library.

## How items get here

Features arrive as issues, get discussed, and move to "Next" when someone is
willing to work on them. An item that sits in "Now" for two releases without
progress moves down — an honest roadmap beats an aspirational one.
