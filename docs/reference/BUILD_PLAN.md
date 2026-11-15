# QModel Build Plan

How to build it, start to finish. Depends on `ARCHITECTURE.md` (project folder) and reference docs 01–08 (this directory). All technical details cited here are verified in those docs.

---

## 0. Decision gates (resolve before/during build)

| # | Decision | Recommendation | When |
|---|---|---|---|
| G1 | **Name** | **RESOLVED 2026-11-14: Planula** (deep-screened CLEAR-WITH-CAUTION — see NAMES.md). Conditions: avoid planula.io (existing SaaS), use GitHub org `planula-ai`, complete formal WIPO/EUIPO clearance before public launch, same-day register planula.dev/.org + PyPI name. | Resolved |
| G2 | Session model | **In-process libtorrent session per CLI invocation** for M1; `qmodel daemon` + control API deferred to M3. Simplest thing that works; resume data makes re-invocation cheap. | Locked for M1 |
| G3 | Tracker | Public trackers + DHT for M0/M1 (magnet template doc 03 §6); **own opentracker instance at M2** when the domain/VPS exist. | Locked |
| G4 | Catalog publishing | **Git repo + PR-based submissions for M1** (unmuzzle's proven CI-gate pattern, doc 02 §4); API submission at M2. | Locked |
| G5 | Hosting posture | Index server on separate infra from seeders (doc 06 §5); R2 as webseed floor (doc 07 §1). | Locked |

---

## 1. Stack (recap)

| Layer | Choice |
|---|---|
| Language | Python 3.13 pinned via `uv` (libtorrent wheels top out at 3.13 — doc 01) |
| P2P | `libtorrent` 2.1.x (PyPI) |
| Crypto | `pynacl` (Ed25519 core) + minisign-format keys for interchange |
| Canonicalization | `rfc8785` (JCS) |
| CLI | `typer` + `rich` |
| Index/API | `fastapi` + SQLite (FTS5) |
| Web UI | `Jinja2` + `htmx` (one codebase, no build toolchain) |
| Tracker (M2) | opentracker v2.2.x on VPS, HTTP+UDP :6969, allowlist flag |
| Infra | Cloudflare R2 (webseed floor) + one Hetzner/OVH VPS (protocol seeder + tracker) |

---

## 2. Build order (dependency graph)

```
M0 SPIKE (see 08-m0-playbook.md — exists, execute as-is)
   │
M1 MVP — the product loop (~2 weeks of evenings/weekends)
   │
   ├─ WP-0 repo bootstrap ──► WP-1 keygen ──► WP-2 pack ─┐
   │                                                       ├─► WP-4 verify+landing ──► WP-5 catalog ──► WP-6 server+UI
   └─────────────────── WP-3 engine (download/seed) ──────┘
   │
M2 REAL (content + infra + own tracker, ~2–4 weeks)
   ├─ WP-7 infrastructure (domain, R2, VPS, opentracker)
   ├─ WP-8 first catalog (top-50 quants, compliance automation)
   └─ WP-9 legal/launch checklist
   │
M3 GROW (daemon, rescue feed, federation — not specced here)
```

Hard rule: **WP-2 and WP-4 are the quality-critical cores** (torrent correctness + verification). Everything else can be rough; these two can't.

---

## 3. Work packages

### WP-0 — Repo bootstrap (half day)

```
<repo>/
  pyproject.tomm          # uv-managed, deps, [project.scripts] qmodel = "qmodel.cli:app"
  .python-version         # 3.13
  qmodel/
    __init__.py           # __version__
    cli.py                # typer app
    torrent.py            # WP-2
    engine.py             # WP-3
    manifest.py           # WP-2
    keys.py               # WP-1
    hf_cache.py           # WP-4
    landing.py            # WP-4 (ollama/lmstudio)
    catalog.py            # WP-5 (read/validate/submit)
    indexsrv/              # WP-6 (fastapi app)
      app.py, search.py, pages/
  catalog/               # git-mirrorable catalog data (WP-5)
  tests/
  .github/workflows/ci.yml
```

CI (GitHub Actions): lint (`ruff`) + tests on Python 3.11/3.12/3.13 (all have libtorrent wheels), plus an RFC 8785 test-vector suite run.

**Acceptance:** `uv run qmodel --help` works in CI on all three Pythons.

### WP-1 — `qmodel keygen` (half day)

- Ed25519 keypair via PyNaCl; persist to `~/.qmodel/keys/publisher.{pub,key}` in **minisign-compatible base64 envelope** (unmuzzle interop, doc 02 §2) with a comment header.
- `qmodel keygen --rotate` later; for now just keygen + fingerprint display (`qmodel keygen --show`).
- Tests: roundtrip sign/verify; fingerprint stability.

### WP-2 — `qmodel pack` (2–3 days) ⭐ quality-critical

`torrent.py`:
- Input: dir or single file. Build **hybrid** torrent (default; `--v2-only` flag available) using `create_file_entry` list + `set_piece_hashes` (code in doc 01 §2).
- Piece size: explicit logic, not libtorrent auto — 8 MiB < 500 GB total, 16 MiB ≥ 500 GB, 32 MiB ≥ 1 TB (table doc 01 §1). Record chosen size in manifest.
- Trackers: the doc 03 §6 template (own tracker slot empty until M2, public UDP trackers live now).
- Webseeds: `--webseed <url>` repeatable; enforce trailing-`/` root + `<name>/<path>` layout rule.
- `add_collection("qmodel/<modelId>")` for BEP 38 cross-torrent seeding.
- Determinism: `no_attributes` flag, no mtimes → **same input bytes must always produce the same infohash**. This is a hard test.

`manifest.py`:
- Full schema from doc 02 §7 (`schemaVersion, modelId, revision, baseModel, upstream, license, files[], magnet, torrentUrl, webseeds, publisher{...}, signature, createdAt`).
- **Dual signing**: (a) JCS-canonical manifest bytes with empty signature fields → one ed25519 sig; (b) `SHA256SUMS` text manifest (sorted, `<sha256>␣␣<path>`) → second sig. Both base64 in the manifest.
- `revision = sha256(SHA256SUMS text)[0:16]`.
- License classification: `execRisk` flag by extension (`.bin/.pt/.ckpt/.pth/.pkl` → true; safetensors/gguf/json/md → false).
- License gate function: SPDX allowlist (Apache-2.0, MIT, BSD-2/3, CC-BY-4.0, CC-BY-SA-4.0, CC0-1.0, OpenRAIL-permissive) + `--allow-restricted` escape hatch for Llama/Gemma/Qwen-licensed entries that pass the compliance packager (auto-embed LICENSE + required Notice file into the payload — doc 06 §2). **Refuse to pack gated-repo content.**

Outputs: `<name>.torrent`, `manifest.json`, `SHA256SUMS`, magnet string on stdout. `--json` on everything.

**Acceptance tests:**
1. Reproducibility: pack twice → identical infohash, identical signature bytes.
2. RFC 8785 vectors pass through our canonicalizer.
3. Tamper test: flip one byte in a file → verify fails with the right file named.
4. Hybrid check: `torrent_info(...).v1() and .v2()` both true; opens in qBittorrent.

### WP-3 — Engine: `qmodel get` / `qmodel seed` (2 days)

`engine.py` (per doc 01 §2, modeled on libtorrent's `client.py`):
- Session: settings pack, listen `0.0.0.0:6881`, DHT bootstrap nodes, narrow alert mask.
- Input: `.torrent` path, magnet, or `<org>/<name>` resolved from catalog (WP-5).
- Progress: rich progress bar, per-file progress, peer/rate stats; `--json` event stream for agents.
- On `torrent_finished_alert`: **keep seeding** (default) until Ctrl-C; `--no-seed` for one-shot.
- Graceful shutdown: save resume data; fast re-entry on next invocation.
- `--sequential` for safetensors shard order (nice-to-have; default rarest-first).
- uTP enabled; UPnP/NAT-PMP mapping on with graceful fallback (doc 03 §8).

**Acceptance:** two-process localhost transfer (seeder in terminal 1, getter in terminal 2, webseed stopped) completes + seeds; resume data round-trips.

### WP-4 — Verify + universal landing zone (2–3 days) ⭐ quality-critical + the wedge

Verification (before anything touches disk as "installed"):
1. Manifest signature vs pinned key (TOFU store `~/.qmodel/known_publishers.json`, abort on mismatch, `--accept-new-key` for deliberate rotation — doc 02 §3).
2. Every file's SHA-256 vs manifest (already computed by libtorrent piece checks, but re-hash per file — cheap insurance, and we need the hash for the blob name anyway).

Landing zone (doc 05 + doc 02 §6):
- `hf_cache.py`: hardlink verified files into `~/.cache/huggingface/hub/models--org--name/blobs/<sha256>`, symlink snapshot dir, `refs/main` ← revision. Zero-copy.
- `landing.py`:
  - `--runner ollama`: generate Modelfile (FROM <gguf path>, TEMPLATE/PARAMETER from manifest metadata), offer `ollama create` (warn about the blob-store copy) — or just print the command.
  - `--runner lmstudio`: `lms import <gguf> --symbolic-link --user-repo org/model` (subprocess, graceful if `lms` missing).
  - `--runner all` (default): HF cache + llama.cpp path printed + optional runners.
- `qmodel where org/model` → prints all four consumer paths + seed status.

**Acceptance:** after `qmodel get`: `HF_HUB_OFFLINE=1 transformers.AutoConfig.from_pretrained` works; `llama-server -m <path>` works; `ollama create` works; `lms import` works; disk usage shows one copy (hardlinks).

### WP-5 — Catalog format + submission (2 days)

Git-mirrorable layout (unmuzzle/mt pattern — docs 02 §4, 04):

```
catalog/
  index.json                 # {schemaVersion, generatedAt, models:[...]} — generated
  models/<org>/<name>.json   # one signed manifest per model (from WP-2)
  publishers.json            # org → pinned pubkey (key continuity)
  LICENSE                    # CC0-1.0 for catalog metadata
```

- `qmodel submit manifest.json`: validates (signature verifies, SPDX on allowlist, webseeds answer range probes with exact byte sizes, files exist, license files present in payload), then opens a PR against the catalog repo. M1: human merges. M2: CI auto-merges like unmuzzle.
- `qmodel search / info / list`: read any catalog copy (local clone, R2 URL, `--index` flag / `QMODEL_INDEX` env).
- Regenerate `index.json` on merge (CI job).

### WP-6 — Index server + web UI (3–4 days)

FastAPI app (`qmodel/indexsrv/`):
- Serves the catalog: browse + FTS5 search (SQLite built from index.json), model pages (card: license, size, quants, seed health, magnet copy button, .torrent download, file list with hashes + execRisk warnings), static `/catalog.json` + `/models/.../manifest.json` (anonymous reads, mirror-friendly).
- Best-effort seed health: scrape own tracker (M2) / public trackers; **absence of health never blocks a download** (mt's rule).
- Pages: home/search, model page, submit guide, about/seeding guide. Jinja2 + htmx + a little vanilla JS; server-rendered; dark mode. This is the "front door" thesis — budget real polish here.
- Deploy: one small VPS (or Fly.io) + Cloudflare in front; R2 mirror for `.torrent` files and the full catalog JSON.

**Acceptance:** a stranger can browse, copy a magnet, `pip install qmodel`, download, verify, run in Ollama — end to end without talking to us.

### WP-7 — Infrastructure (M2, 2–3 days)

- **Domain + name** (G1) → DNS, TLS.
- **R2 bucket**: mirror payload layout exactly as webseed URLs promise (`<bucket>/<org>/<name>/<files>`); rclone sync script; verify egress-free serving.
- **VPS (Hetzner CPX22 or OVH VPS-2)**: build + run **opentracker** (`git clone git://erdgeist.org/opentracker && make`, dual-stack HTTP+UDP :6969; start without allowlist, add `-DWANT_ACCESSLIST_WHITE` when catalog is stable); systemd unit; run the always-on seeder (`qmodel seed` via systemd, 20 TB included traffic — doc 07 §2).
- **Catalog git repo** public (GitHub + Codeberg mirror per mt's pattern); R2 auto-sync on merge.
- Re-point WP-2's tracker slot at `udp://tracker.<name>.org:6969/announce` (keep public trackers as fallbacks).

### WP-8 — First real catalog content (M2, 3–4 days incl. bandwidth time)

- Pick top ~50 popular open-license quants (Apache-2.0/MIT tier first: Qwen3, SmolLM, Phi, Mistral, DeepSeek, Gemma 4).
- Compliance automation: packager embeds LICENSE/NOTICE + license metadata per model (doc 06 §1–2); verify no gated repos.
- Download → verify against upstream HF fingerprints (Pirate Face's while-HF-exists check — doc 02 §4) → pack → upload payload to R2 → submit manifests → seeder box joins swarms.
- Costs: R2 ~$10–20/mo total (doc 07 §3), VPS €6–25/mo.

### WP-9 — Legal & launch checklist (M2, 1–2 days + waiting time)

- DMCA agent designation + registration (copyright.gov; renew every 3 years).
- Site pages: Terms, Privacy, Listing Policy, Takedown, **Revocations** (publisher-requested delistings), attribution.
- Repeat-infringer policy (submission bans).
- Final name/trademark screen (G1).
- Launch: r/LocalLLaMA post, HN "Show HN", submit our torrents to Pirate Face/drforbin for cross-discovery (same swarms, free discoverability — ARCHITECTURE.md §12).

---

## 4. Testing strategy

| Layer | What |
|---|---|
| Unit | JCS RFC 8785 vectors; manifest sign/verify roundtrip; tamper detection; SPDX gate; piece-size picker; execRisk classifier |
| Torrent correctness | **Reproducible infohash** (pack twice, byte-compare); hybrid v1+v2 metadata present; `.torrent` parses in qBittorrent |
| Integration | Two-session localhost transfer (seeder + getter processes, webseed down); resume-data roundtrip; TOFU pin/mismatch/rotation |
| Landing zone | HF-cache offline load; `ollama create`; `lms import --symbolic-link`; hardlink single-copy disk usage |
| E2E (CI, weekly) | A `verify_release.py` in the spirit of unmuzzle: pull N catalog entries over both transports, verify, probe mirrors/trackers |
| Interop (manual gate) | qBittorrent joins swarm; Transmission via v1 half of hybrid; aria2 magnet |

## 5. Timeline reality check

| Milestone | Scope | Estimate |
|---|---|---|
| M0 spike | 08-m0-playbook.md | 1–2 days |
| M1 MVP | WP-0…WP-6 | ~12–15 focused days |
| M2 real | WP-7…WP-9 | ~6–9 days + lead time (domain, DMCA agent registration) |
| M3 grow | daemon, rescue feed, browser download, federation | later |

Sequencing note: WP-7's domain decision is the long pole (G1) — start the name screen during M1, not after.

## 6. Build-session risks & mitigations

| Risk | Mitigation (source doc) |
|---|---|
| libtorrent 2.1.1 lacks v2-webseed coalescing fix | Don't benchmark v2 webseed perf in M0; check `lt.__version__` at runtime; acceptable (01 §pitfalls) |
| Reproducible infohashes break (mtime/attrs leaking in) | `no_attributes` flag + no mtimes + test #WP-2.1 makes it a hard gate (01) |
| Webseed layout mismatch (silent 404s) | Enforce trailing-`/` + layout rule in packer; probe range requests at submit time (02 §4 unmuzzle CI) |
| NAT makes local testing flaky | Test with explicit `--peer 127.0.0.1:6881` style wiring or tracker on localhost first (03 §8) |
| Piece-size auto heuristic surprises | Explicit piece-size logic, never rely on `piece_size=0` (01 §1) |
| Legal exposure via user submissions | SPDX gate at pack AND submit; metadata-only for gated repos; takedown + revocations pages (06 §3–4) |

## 7. Definition of done

- **M0:** two-terminal demo (08 playbook exit criteria).
- **M1:** stranger installs from PyPI, finds a model on the web UI, downloads via swarm, verifies signature, runs it in Ollama — no human in the loop, seeding stays on.
- **M2:** own tracker + R2 floor live, 50 real models seeded, legal pages up, public launch post written.
