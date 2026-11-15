# QModel Reference Docs

Deep-research doc set compiled 2026-11-14 (all facts web-verified by research agents unless marked otherwise). This is the "figure out everything start to finish" library that backs `ARCHITECTURE.md` in the project folder.

## Doc map

| File | What it covers |
|---|---|
| `01-bittorrent-v2-and-libtorrent.md` | BEP 52 internals, hybrid torrents, piece sizing, magnets, webseeds, client support matrix, full libtorrent Python API reference + working code |
| `02-trust-and-manifests.md` | Canonical JSON (JCS), ed25519 vs minisign, TOFU key pinning, unmuzzle/mt/Pirate Face trust designs, pickle safety, HF cache layout, QModel manifest schema |
| `03-discovery-tracker-dht.md` | HTTP/UDP tracker protocols, opentracker, DHT, PEX, magnet field best practices, NAT traversal, what each competitor runs |
| `04-competitive-landscape.md` | Full teardown of all 8+ players, the graveyard, HF/NVIDIA context, top 5 open differentiation opportunities |
| `05-local-runner-integration.md` | Ollama, LM Studio, llama.cpp, transformers/HF cache — the "universal landing zone" strategy |
| `06-legal-and-licensing.md` | Verified license terms (Apache/MIT/Llama/Gemma/Qwen), DMCA §512 safe harbor, Grokster, hosting AUPs, the QModel name-collision problem |
| `07-seeding-economics.md` | Verified R2/B2/Hetzner/OVH pricing, cost of being the webseed floor, incentive design, home-bandwidth math |
| `08-m0-playbook.md` | The concrete two-terminal spike plan — exact steps, code, exit criteria |

## The five findings that most change the plan

1. **"QModel" is taken.** An active enterprise AI-model platform (qmodel.tech / github.com/qiantongtech/qModel) uses the exact name in the same industry. Rename before anything public.
2. **R2 egress is free — this solves cold start.** Cloudflare R2 charges $0.015/GB-month storage, **$0 egress**. A webseed floor for the top 50 popular quants costs **$9–19/month total** no matter how much the swarm downloads. (07)
3. **Trust root is a real design fork.** Pirate Face's trust root is Hugging Face itself; mt/unmuzzle use signed manifests + TOFU. Best design: signed manifests (Ed25519 + minisign interchange) with piece-level v2 verification *during* download. (02)
4. **The universal landing zone is the biggest open gap.** Nobody ships one download that lands in Ollama + LM Studio + llama.cpp + transformers simultaneously. Verified mechanics for all four exist. (05)
5. **Hybrid v1+v2 torrents are mandatory in 2026.** Transmission, aria2, and rtorrent still cannot download pure v2 torrents. Pirate Face *requires* hybrid for multi-file. (01)
