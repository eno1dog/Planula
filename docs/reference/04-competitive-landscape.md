# Competitive Landscape (verified 2026-11-14)

All facts verified by direct fetch of sites/repos/PyPI unless marked [I] (claimed by operator, JS-rendered/unverifiable).

**Framing event:** NVIDIA agreed to acquire Hugging Face for **$12.9B on 2026-09-03**; DOJ inquiry followed (2026-10-28). Every player below is partly a response to "one company holds the files, the list, and the discussion."

## Summary table

| | Surface | Catalog (verified) | Catalog openness | Trust model | Seeding | Killer weakness |
|---|---|---|---|---|---|---|
| **Pirate Face** | Web + pip hook (`pirateface`) + `pf` CLI + agent skills | ~25.5k [I] | server-side DB, no public forkable catalog found | **HF fingerprints** + account-key submissions; no publisher signatures | own UDP tracker + DHT, points economy, rescue feed, `pf restore` | trust root = HF; closed catalog; invasive `.pth` hook; no runner landing zone |
| **Model Torrent (mt)** | Go CLI + static web + HF-API shim | 7 entries | **catalog.json in git (CC0), Codeberg/HTTPS/IPFS mirrors** | Ed25519 signed manifests (keyrings TBD) | `mt get` seeds by default; Hetzner seedbox; R2 webseeds; `mt pack`; WebTorrent-hybrid for small files | 7 models, 1 star, no keyrings yet |
| **unmuzzle** | Python CLI + MCP server | ~1 flagship | plain JSON index in git + R2 + IPFS, PR-to-publish | minisign manifests, TOFU keys, package-pinned root | web-seeded torrents + HTTP mirrors + IPFS | near-empty catalog; aria2/minisign externals; censorship-ablation positioning |
| **hf-torrent** | Python CLI + local web UI | 0 (a tool, not a catalog) | none | piece hashes only | none | no discovery/verification/community |
| **Modelswarm** | experimental CLI + landing page | 0 public | signed releases on Bitsocial profiles | publisher keys + **piece-level 16 KiB verification during download** | not live | idea-stage; tied to Bitsocial ecosystem |
| **drforbin.ai** | curated index + news + guides | 12 listings, 7.35 TB | site HTML + RSS + API | human review vs official HF model card | site seeds its own listings | tiny; manual; dies with its seedbox |
| **Academic Torrents** | web + API + DB dump | 419 TB research data | database.xml dump; collections | community + institutional mirrors | Smartnodes, seedbox sponsors, university seeders, webseeds | 2014 UX; not model-shaped |
| *(graveyard)* modelregistry.io / llama.garden | index / Nostr listings | ~49 / 0 | static / Nostr events | none / PoW | mostly **0-seed swarms** | the genre's core failure mode |

Also live: **duckweights.com** (permissive mirror on R2, hybrid torrents, community features, "Flock" seeding program) and **LLM Torrents** (149 models, 119 seeding, no-gated-rehost policy) — both worth watching.

## Key details worth knowing

### Pirate Face (the leader)
- Catalog tied to **pinned HF commit revisions**; multi-file torrents must be **hybrid v1+v2**; magnet-only submissions rejected.
- pip package installs a `pirateface.pth` **Python-startup hook** that serves swarm bytes into the HF cache — zero-code-change, but invasive (runs in every Python process) and pinned to Python 3.12/3.13.
- Points economy: 25 pts per 250 GB seeded; 1 pt per 3 seed-hours at 10 GB scaled by √(GB/10). Rescue feed as JSON for agents; heartbeat protocol checks every 6h.
- JS-rendered site; **catalog data is not forkable** — the list is their server (Modelswarm's central critique).

### Model Torrent (the protocol purist)
- PROTOCOL.md is the best spec artifact in the genre: identity = infohash not domain; quant rule (hash the file, not the folder); **protocol-level SPDX license gate**; anonymous reads; webseeds never the trust root; ranking explicitly out of scope.
- Live today: 4 real GGUFs seeded 24/7 from one small Hetzner box + R2 webseed; memory-capped WebTorrent-hybrid process for browser peers of small files (8B excluded — WebRTC would OOM a 3.7 GiB box).
- AGPL-3.0 code, CC0 catalog metadata, foundation structure planned ("kill the $12.9B payout path in the charter").

### unmuzzle (the agent-native one)
- `--json` on every command, MCP server, AGENTS.md as canonical agent protocol; zero-dependency Python.
- Flagship model is a censorship-ablated Qwen — the positioning narrows the audience and spooks institutions.
- Best index distribution design: git + R2 + IPFS, all forkable; TOFU; package-pinned root key.

### drforbin.ai (the curated index)
- "12 listings · 7.35 TB indexed · 0 files hosted." `urn:btih` displayed as "the model's permanent ID." Human review before listing; official-creator badge. The newsletter is real editorial. Honest about being small.

### Academic Torrents (the longevity proof)
- 501(c)(3) nonprofit, 13+ years, seedbox-vendor + university sponsorship, published DMCA log, "never received an order to turn over user information." Longevity came at the cost of 2014 UX.

## The graveyard lesson

modelregistry.io: majority of ~49 listings show **0 seeds**. llama.garden: "0 relays, 0 torrents." The genre's failure mode is not takedowns or legality — it's **dead swarms**. Product problem = swarm health + landing in the tools people use, not magnet lists.

## Top 5 open differentiation opportunities (Nov 2026)

1. **Universal landing zone** (biggest gap): one download → Ollama (generated Modelfile + `ollama create`) + LM Studio (`lms import --symbolic-link`) + llama.cpp (raw path) + transformers (valid HF-cache snapshot). Nobody ships all four today (Pirate Face 1/4, unmuzzle 2/4, mt 0/4). See doc 05.
2. **Open, forkable catalog at scale**: Pirate Face has mass but a closed catalog; mt has an open catalog of 7. Nobody combines both.
3. **Trust that survives Hugging Face**: HF-fingerprint verification while HF exists + signed manifests + TOFU + piece-level v2 verification that outlives it.
4. **Browser-first download for large models**: mt proved memory-capped WebTorrent-hybrid works for small files only; a polished hybrid HTTP-range + WebTorrent-worker UX is open.
5. **Institutional posture Pirate Face can't copy**: its pirate branding is fixed. Protocol-level SPDX gate + creator-submitted "official" magnets + nonprofit/asset-lock playbook → universities, libraries, and publishers themselves ("every release ships an official magnet, the way Linux distros ship ISO torrents").

## Sources

- Pirate Face: https://pirateface.co/ · PyPI https://pypi.org/pypi/pirateface/json · https://github.com/pirateface/pirateface_hub
- Model Torrent: https://github.com/modeltorrent-foundation/mt (PROTOCOL.md, SCOPE.md, catalog.json) · https://modeltorrent.org
- unmuzzle: https://pypi.org/project/unmuzzle/ · https://github.com/zengjiajun0623/unmuzzle-hub
- hf-torrent: https://hf-torrent.com/ · https://github.com/Block233/huggingface-torrent
- Modelswarm: https://github.com/bitsocialnet/modelswarm
- drforbin.ai: https://drforbin.ai/ · Academic Torrents: https://academictorrents.com/docs/about.html
- Graveyard checks: https://modelregistry.io · https://llama.garden · https://duckweights.com · https://www.llmtorrents.com
