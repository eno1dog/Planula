# Seeding Economics & Cold-Start Strategy

All pricing verified from provider pricing pages — 2026-11-14.

## 1. The single most important economic fact

**Cloudflare R2 egress is free.** Storage $0.015/GB-month; Class B reads (webseeding = S3 GetObject range requests) $0.36/million; **egress to internet $0 regardless of volume**. A viral 40 GB model downloaded 10,000 times = 400 TB served = **$0 egress** (vs ~€380+ Hetzner overage, ~$14,000+ AWS S3).

→ The rational architecture (and Model Torrent's, verified): **R2 = always-on HTTP webseed floor; Hetzner/OVH VPS = BitTorrent protocol peer + tracker; community = the actual capacity.**

## 2. Verified infrastructure pricing

| Provider | Storage/bandwidth | Cost |
|---|---|---|
| **Cloudflare R2** | storage $0.015/GB-mo; egress **free**; Class B ops $0.36/M | webseed floor: **~$15/TB/month all-in** |
| **Backblaze B2** | storage $6.95/TB-mo; free egress up to **3× average monthly storage**, then $0.01/GB; unlimited via CDN partners | archive tier; 3× rule limits hot floor |
| **Hetzner Cloud** (EU) | CPX02 (1c/1GB) €5.49/mo → CPX42 (8c/16GB) €59.49/mo; **20 TB traffic included**, €1.00/TB overage; ~300–500 Mbit sustained | cheapest metered egress; protocol seeding + tracker |
| **OVHcloud VPS** | $4.54–23.37/mo, **unlimited traffic at 500 Mbps–3 Gbps** | best raw seeder bandwidth-per-dollar (3 Gbps ≈ 30 TB/day theoretical) |

## 3. Cost of being the webseed floor (top-50 popular GGUF quants)

Typical popular-GGUF band: small 1–5 GB, mid 5–20 GB, large 20–40 GB (verified data points: Qwen3-8B Q4_K_M ≈ 4.7 GiB; gemma-4-12B ≈ 6.6 GB; Qwen3.6-27B/35B ≈ 16–21 GB).

| Scenario | Total stored (50 torrents) | R2 cost/month |
|---|---|---|
| Conservative (12 GB avg) | 600 GB | **$9.00** |
| Realistic (18 GB avg) | 900 GB | **$13.50** |
| Heavy (25 GB avg incl. flagships) | 1.25 TB | **$18.75** |

Plus one Hetzner/OVH VPS (€6–25/mo) as the always-on protocol peer, and demand costs nothing.

## 4. What a home seeder contributes (Ookla Sept 2026)

Median fixed upload: US ~72 Mbps, Germany ~38–69 Mbps.

| Sustained upload | Per day | 5 GB model | 40 GB model |
|---|---|---|---|
| 10 Mbps (old line) | ~105 GB/day | ~70 min | ~9.3 h |
| 30 Mbps (EU typical) | ~315 GB/day | ~23 min | ~3.1 h |
| 72 Mbps (US median) | **~758 GB/day** | ~9.5 min | ~1.3 h |

One median US home seeder ≈ 0.75 TB/day → ~15–75 complete mid-size downloads daily. Ten modest home seeders ≈ a Hetzner server's monthly 20 TB in a week, at $0. For the 5–50 GB band, 5–20 seed-by-default CLI users + the R2 floor is comfortably overprovisioned; the floor exists for the cold long tail.

## 5. Seeder accumulation pattern (2025–26 observed)

- Pirate Face's ~35k seeders / ~15k active torrents = [claimed, unverified] ≈ 2.3 seeders/torrent median — consistent with a long-tail catalog where the floor matters.
- Verified: LLM Torrents 149 models / 119 seeding (80% live-seed rate); mt = 4 production torrents on one small box; Academic Torrents 419 TB over 12+ years.
- Pattern: HTTP webseed floor guarantees availability at index-time; community seeders accrete onto the popular head within days (each CLI download = a seeder); the long tail stays floor-dependent indefinitely. **Floor cost scales with catalog size (~$15/TB/mo), not with demand — demand is free on R2.**

## 6. Incentive design patterns

| Pattern | Verdict for QModel |
|---|---|
| Private-tracker ratio economy | proven 20 yrs but requires accounts + enforcement — conflicts with "no account" ethos and weakens the legal posture |
| "BitTorrent v2 credits" | **does not exist as a standard** — BEP 52 added hashing, not incentives; build at catalog/CLI layer only |
| Seed-by-default CLI (`mt get`) | ✅ the core answer — every download becomes seeding capacity; `--no-seed` opt-out |
| Seed packs (`mt pack popular`) | ✅ one command seeds the canonical popular set |
| Rescue queue + leaderboards | ✅ Pirate Face pattern; strongest motivator is preservation urgency, not ratios |
| Agents/automation | ✅ Pirate Face agents page + heartbeat (checks every 6h, 20 GB reserve, one model per run) |
| Institutional anchoring | ✅ Academic Torrents' 12-year survival via seedbox sponsors + universities |
| Signed-manifest reputation | ✅ makes it safe for strangers to seed (unmuzzle/mt/LLM Torrents all do this) |

**QModel cold-start stack:** R2 webseed floor → seed-by-default CLI → one swarm per canonical release (concentrate, never fragment) → small curated catalog first (50 well-seeded populars beat 25k dead torrents) → rescue queue → institutional/publisher posture.

## Sources

- R2 pricing: https://developers.cloudflare.com/r2/pricing/ (updated 2026-10-30)
- B2 pricing: https://www.backblaze.com/cloud-storage/pricing
- Hetzner: https://www.hetzner.com/cloud/regular-performance/ · agreement https://www.hetzner.com/legal/cloud-server/
- OVHcloud: https://www.ovhcloud.com/en/vps/
- Ookla Speedtest Global Index (Sept 2026): https://www.speedtest.net/global-index/united-states
- mt seeder docs: https://raw.githubusercontent.com/modeltorrent-foundation/mt/main/docs/run-your-own-seeder.md
