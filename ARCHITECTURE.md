# QModel — Architecture & Plan

**Open-weight models, distributed by swarm.**

- Status: Planning (v0.1 draft)
- Date: 2026-11-14
- Owner: Liam

---

## 1. Vision

Downloading a 100 GB+ open-weight model today means pulling it from one central host (usually Hugging Face) over HTTP. That's slow at exactly the moment everyone wants a new release (traffic spikes), expensive for whoever runs the host (bandwidth bills), and fragile when the host rate-limits, deplatforms, or disappears.

Torrenting fixes all three problems — and unlike movie torrenting, **sharing open-weight models is legal**. The licenses (Apache-2.0, MIT, Llama Community License, Qwen, etc.) permit redistribution. We get the distribution advantages of P2P without the legal exposure of a piracy site.

The one-sentence pitch:

> **A place to discover and download open-source AI models from a swarm of peers instead of one server — with cryptographic proof you got the exact bytes the publisher released.**

## 2. What the market scan found (November 2026)

This space went from empty to crowded in 2025–2026. Before building, know who's already here:

| Project | What it is | Weakness (our opening) |
|---|---|---|
| **Pirate Face** (pirateface.co) | The big one: ~25,500 model torrents, ~35,300 seeders. Directory + seeding guides + HF webseeds + pip package. | Directory-first, community-run. It's a catalog, not a product. UX is for contributors, not casual users. |
| **Model Torrent** (modeltorrent.org) | Go CLI (`mt`) + foundation-run catalog (git/HTTPS/IPFS mirrors), signed manifests, AGPL. | Foundation-operated. Catalog is small (a handful of GGUFs). |
| **hf-torrent** | CLI: scans HF cache, makes torrents, downloads via libtorrent. Web + CLI. | A tool, not an ecosystem. No discovery moat. |
| **unmuzzle** | Censorship-resistant, agent-native, signed manifests (minisign), HF-cache-compatible, zero-dep Python. | Positioned around censorship resistance and agent workflows, not human users. |
| **Modelswarm** (Bitsocial) | Decentralized publisher identity, piece-level verification during download, HF-API-compatible local endpoint. | Idea/experimental stage. Tied to Bitsocial's blockchain ambitions. |
| **drforbin.ai** | A clean magnet-link index with verified model cards. | Index only — no client, no seeding. |

**Takeaways:**

1. The idea is validated — the ecosystem exists and is growing. We are not too late; nothing has "won."
2. The *plumbing* (torrents of models, signed manifests, webseeds from HF) is now well-understood prior art. We should copy the good patterns, not reinvent them.
3. The **unserved user is the casual local-model user** — the person running Ollama or LM Studio who wants a quantized GGUF and doesn't know what a tracker is. Every existing tool is built for ML engineers, archivists, or agents. Nobody owns "the swarm-native model hub with a great web UI that talks to the tools people already run."

## 3. Positioning

**Recommended:** *QModel is the friendly front door to the model-torrent ecosystem.* A polished web UI for discovery (search, model cards, quant variants, seed health), a CLI that downloads into the tool you already use (HF cache layout, Ollama import), and seeding that is on by default and invisible.

In one line: **"Ollama's model library, powered by a swarm."**

What we deliberately are **not**:

- Not a piracy site (open weights only, license metadata is first-class)
- Not a new torrent client (we use libtorrent)
- Not a blockchain/decentralized-identity project (yet — see Open Questions)
- Not competing with HF on hosting, inference, or model cards — we index and mirror

**Alternative positions considered:** (a) pure directory like drforbin — low effort, no moat; (b) agent-native index like unmuzzle — strong but niche, and unmuzzle executes it well; (c) censorship-resistance focus — important but politically loud, and unmuzzle/Modelswarm own it. The friendly-UI + local-runner-integration gap is the biggest and least defended.

## 4. System overview

```
                        ┌─────────────────────────────────────────────┐
                        │                 qmodel.dev (or self-host)   │
                        │  ┌───────────────┐      ┌────────────────┐  │
                        │  │  Web UI       │      │  Index API      │  │
   browser  ──HTTPS──▶  │  │  (search,     │◀────▶│  (FastAPI +     │  │
                        │  │   model cards,│      │   SQLite)      │  │
                        │  │   magnets)    │      └────────────────┘  │
                        │  └───────────────┘             ▲             │
                        └────────────────────────────────┼─────────────┘
                                                         │ announce/submit
                                                         │ (HTTPS tracker)
   ┌────────────────────────────────────────────────────┼───────────────┐
   │                     THE SWARM (BitTorrent v2)       │               │
   │                                                    │               │
   │  ┌──────────────┐   ┌──────────────┐   ┌──────────────┐            │
   │  │ qmodel CLI   │   │ qmodel CLI   │   │ any client   │            │
   │  │ (seeder)     │◀─▶│ (downloader) │◀─▶│ (qBittorrent │            │
   │  └──────────────┘   └──────────────┘   │  etc.)       │            │
   │        ▲                   ▲          └──────────────┘            │
   │        └──── DHT + PEX + HTTPS tracker bootstrap ──────┘            │
   │                                                                    │
   │        Webseeds (fallback): HF / R2 / any HTTP mirror              │
   │        ◀── zero-seed availability, never the trust root ──         │
   └────────────────────────────────────────────────────────────────────┘
```

Three planes, cleanly separated:

1. **Discovery plane** — the index/catalog + web UI. Centralized to start (like every torrent site's front end), but the *catalog data* is a plain JSON/git artifact anyone can mirror (pattern proven by unmuzzle and Model Torrent).
2. **Trust plane** — signed manifests. The signature, not the host, is the root of trust. Works identically whether bytes come from a peer, a webseed, or a USB stick.
3. **Data plane** — BitTorrent v2 swarms, open to any standard client. DHT + PEX for peer discovery; a lightweight HTTPS tracker for bootstrap; webseeds for cold-start availability.

## 5. Components

### 5.1 `qmodel` CLI (Python, the main deliverable)

```
qmodel keygen                          # ed25519 publisher identity
qmodel pack ./my-model --name org/model   # create torrent v2 + manifest
qmodel submit manifest.json            # publish to an index
qmodel search "qwen 32b gguf"          # query catalog
qmodel info org/model@q4_k_m           # show manifest, seeds, license
qmodel get org/model --dest ./models   # download + verify + seed-on-complete
qmodel seed org/model                  # explicit long-running seed
qmodel daemon                          # (later) background engine, API for UI
```

Design rules:

- **Downloads land in the HF cache layout** (`models--org--name/snapshots/<sha>/...`) so `transformers`, and anything HF-compatible, loads them with zero changes (pattern from unmuzzle/Modelswarm).
- **Seeding is the default.** After `get` completes, the client keeps seeding until the process exits; `qmodel daemon` makes it persistent. One-flag opt-out (`--no-seed`).
- Every command takes `--json`. Agent-native from day one (cheap to do, big distribution win).
- GGUF downloads can additionally emit an `ollama create` invocation / Modelfile so local-runner users are one command from running the model.

### 5.2 Engine (libtorrent via Python bindings)

- **libtorrent 2.1.x** (`pip install libtorrent`, wheels on PyPI since 2.1.1, Aug 2026). Battle-tested (qBittorrent's engine), full **BitTorrent v2** support, Python bindings are first-party.
- We embed libtorrent as an in-process session inside the CLI; a `daemon` mode with a JSON-RPC/HTTP control surface comes later (same pattern ftorrent uses: frozen Python engine + thin front end).
- Standard client interop: anything qBittorrent/Transmission can seed, we can download, and vice versa.

### 5.3 Index + API (FastAPI + SQLite)

The catalog is a **plain, mirrorable artifact** first and a website second:

```
catalog/
  index.json                    # full catalog, regenerated
  models/org__model/
    manifest.json               # signed manifest (below)
    torrent.torrent             # v2 hybrid .torrent file
```

- The FastAPI app serves the catalog over HTTP with search (SQLite FTS5), sorts by seed health, shows model cards.
- Publishing = PR/submit a `manifest.json` (gate: license check + manifest signature must verify). Mirrors sync the git repo or the JSON dump; anyone can run one.
- A reference tracker (HTTP announce, e.g. `opentracker`-style or a small FastAPI tracker to start) plus seed-health scraping for the UI.

### 5.4 Web UI (server-rendered, small)

- FastAPI + Jinja2 + htmx (+ a little vanilla JS). One codebase, one deploy, good-enough interactivity for search/magnet-copy/seed-health. No SPA until there's a reason.
- Pages: home (browse/search), model page (card, license, quant variants, file list with sizes + hashes, seed graph, magnet + .torrent download), submit, about/seeding guide.
- Distinct quality bar vs. existing directories: this is the "front door" thesis, so the UI is a core feature, not an afterthought.

## 6. Signed manifest (the trust root)

One JSON file binds everything together:

```json
{
  "schema": "qmodel.manifest/1",
  "name": "qwen/qwen3-8b-gguf",
  "version": "2026-05-01",
  "license": "Apache-2.0",
  "upstream": "https://huggingface.co/Qwen/Qwen3-8B",
  "base_model": "Qwen/Qwen3-8B",
  "quant": "Q4_K_M",
  "files": [
    {
      "path": "qwen3-8b-q4_k_m.gguf",
      "size": 5030113744,
      "sha256": "…",
      "merkle_root": "…"     
    }
  ],
  "info_hash_v2": "…",
  "magnet": "magnet:?xt=urn:btih:…",
  "webseeds": ["https://huggingface.co/…/resolve/main/…"],
  "published": "2026-11-14T00:00:00Z",
  "publisher": "qmodel:ed25519:<pubkey-fingerprint>",
  "signature": "ed25519 sig over canonical JSON"
}
```

Key decisions:

- **BitTorrent v2 (BEP 52), hybrid torrents.** Per-file SHA-256 Merkle trees over 16 KiB blocks: every block is verified on arrival (not just per-piece), files are independently verifiable, and **identical files across torrents share a Merkle root** — meaning different quants/repos that contain the same file literally help seed each other. Hybrid v1+v2 keeps legacy clients in the swarm.
- **ed25519 signatures** (PyNaCl) over canonical JSON; publisher keys pinned on first use (TOFU). Compatible-in-spirit with unmuzzle's minisign approach — worth aiming for manifest-level interop with their index.
- **Webseeds are accelerators, never the trust root** (Model Torrent's phrase — it's exactly right). HF `resolve/main` URLs go into the torrent's `url-list`, guaranteeing the swarm works at zero peers, but verification always goes through the signed manifest.
- **Format safety flags:** safetensors/GGUF download normally; pickle-based formats (`.bin`, `.pt`, `.ckpt`) and repos shipping executable code are flagged and require explicit confirmation. Integrity ≠ safety — a signature proves who published and that it's unmodified, not that it's harmless.

## 7. The cold-start problem (the real boss fight)

A model-torrent site dies one way: user clicks download, zero seeders, nothing happens, never comes back. Strategy, in order of importance:

1. **Webseeds from HF/R2 as the permanent floor.** Every torrent carries upstream HTTP URLs. A downloader at zero peers still completes — they just pay the bandwidth cost like today. Peers make it faster when they exist, not required when they don't.
2. **Seeding by default** in the CLI (§5.1). The `get` → seed pipeline is the whole growth loop; every download strengthens the swarm it came from.
3. **Concentrate swarms, don't fragment them.** One torrent per canonical release (not per uploader) — everyone downloading `Qwen/Qwen3-8B` joins the same swarm. This is the structural advantage over movies: a model has exactly one correct set of bytes per release, so swarm bandwidth concentrates (the DeepSeek release pattern: 510 GB, one immutable artifact, everyone wants identical bytes).
4. **Curate the catalog small and popular first.** 50 well-seeded popular quants beat 25,000 dead torrents. Health stats on the UI; an "at-risk seeds" rescue view (Pirate Face's pattern) later.
5. Later (v2+): seed credits/leaderboards, federation of index mirrors.

## 8. Security & integrity summary

| Threat | Mitigation |
|---|---|
| Corrupted/malicious chunk from a peer | v2 Merkle trees verify every 16 KiB block on arrival; bad blocks discarded and refetched |
| Swapped/re-poisoned torrent file | Signature on manifest is the trust root, not any host |
| Publisher key compromise | Key pinning (TOFU) + rotation procedure; fingerprint shown in UI |
| Malicious model files (pickle RCE) | Format flags, safetensors-preferred warnings, no silent execution |
| Index takedown / censorship | Catalog is mirrorable plain files; swarms + DHT survive index loss |
| Legal exposure | Open-licensed weights only; license is a required manifest field; automated license checks at submit |

## 9. Tech stack

| Layer | Choice | Why |
|---|---|---|
| Language | Python 3.11+ | libtorrent bindings are first-party Python; fastest path to working P2P |
| P2P engine | libtorrent 2.1.x (`libtorrent` on PyPI) | v2 torrents, DHT, PEX, webseeds, magnet; qBittorrent-grade engine |
| CLI | Typer + Rich | Fast to build, good help/progress UX |
| Crypto | PyNaCl (ed25519) | Small, auditable, modern |
| Index/API | FastAPI + SQLite (FTS5) | One process, easy self-host, easy mirror |
| Web UI | Jinja2 + htmx | One codebase with the API; no build toolchain |
| Tracker | HTTP(S) announce in FastAPI to start; graduate to opentracker if load demands | Don't scale what hasn't been asked for |
| Packaging | `uv` + PyPI; later PyInstaller freeze (ftorrent pattern) | pip-installable day one |

## 10. Roadmap

**M0 — Spike (1–2 days).** Prove the pipeline end-to-end in this folder:
`pack` a small real model (a ~500 MB GGUF) → v2 hybrid torrent + manifest → run tracker + seed from one process → `get` from another → verify → confirm qBittorrent can join the same swarm. *Exit: a two-terminal demo.*

**M1 — MVP (1–2 weeks).** Full CLI (`pack/submit/search/info/get/seed`), signed manifests + keygen/TOFU, index server with web UI (browse, search, model page, magnet copy), HF-cache-layout downloads, seeding-on-complete. *Exit: a stranger can pip install, find a model on the web UI, and download it from our seedbox while seeding it back.*

**M2 — Make it real (month 2).** Seed the catalog with the top ~100 popular quants (webseed-backed floor), Ollama import path, `--json` everywhere + basic agent docs, seed-health scraping + display, mirror/PR-based catalog publishing, first external seeder recruitment.

**M3 — Grow (months 3+).** `qmodel daemon` + tray/UI app, rescue feed for at-risk torrents, manifest interop with unmuzzle index, optional federated mirrors, seed stats/leaderboards.

## 11. Risks

1. **Seeding is a kindness, not a market.** Bandwidth costs seeders money and exposes their IP. Mitigation: webseed floor + seed-by-default + small popular catalog. This is the risk that kills most P2P projects — take it seriously.
2. **HF is good and getting better** (Xet caching, etc.). We survive by being complementary (index + swarm + runner integration), not by needing HF to fail.
3. **Crowded field.** Six competitors already. Our edge is UX + local-runner integration; if we execute that poorly, we're the seventh directory.
4. **libtorrent wheel availability** tracks specific Python versions (3.13 at the latest wheels) — pin the interpreter (`uv`, `.python-version`) to keep installs boring.
5. **License edge cases** (e.g., Llama's license, "open" models with restrictive terms). Mitigation: license is a first-class manifest field; conservative submit gate; per-entry SPDX display.

## 12. Open questions

1. **Central index vs. federated-first?** Recommendation: build central, design the catalog artifact for mirroring from day one (git-syncable), federate when someone asks. Agree?
2. **Should we aim for manifest interop with unmuzzle's index** (shared schema subset) rather than a bespoke format? Costs a little flexibility, buys catalog network effects on day one.
3. **Domain/branding:** "QModel" collides with several existing uses (quantum computing, etc.). Worth a naming pass before the MVP.
4. **Public infrastructure (tracker + seedbox + domain)** — a ~$20–40/mo VPS is the minimum viable backbone for M1. Who runs it, under what account?
5. **Do we submit our torrents to Pirate Face / drforbin too?** Probably yes — same swarms, more discoverability, zero extra cost.

---

*Next step: M0 spike — see §10. The two-terminal demo either works in an afternoon or teaches us something that changes this doc.*
