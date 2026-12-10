# Peer Discovery: Tracker, DHT, PEX, Magnets

Verified from BEP 3/5/11/15 text, opentracker project page, and live competitor configs — 2026-11-14.

## 1. HTTP tracker (BEP 3)

Announce = GET with `info_hash` (20 raw bytes, URL-escaped), `peer_id`, `port`, `uploaded/downloaded/left`, optional `event` (started/completed/stopped), `compact=1` (BEP 23, use it), `numwant`. Response = bencoded dict: `interval`, `peers` (6-byte packed IPv4 pairs with compact), `complete`/`incomplete`. `/scrape?info_hash=...` → `{complete, downloaded, incomplete}` per hash — this is how sites build seed-count columns.

## 2. UDP trackers (BEP 15) — preferred at scale

- ~50% less traffic than HTTP announce (4 packets vs ~10).
- Handshake: `connect` with magic `0x41727101980` → unguessable `connection_id` (anti-spoof); then `announce` (action 1) / `scrape` (action 2, up to ~74 infohashes per request) / `error` (3). Retransmit backoff `15 × 2^n` s.
- v2 torrents announce with the 20-byte-truncated SHA-256 infohash (spec-compliant trackers must accept; test yours).

## 3. opentracker — the tracker to run

- **Actively maintained: v2.2.1 released 2026-11-10** (v2.0.0 dropped libowfat dep; v2.2.0 halved per-torrent memory). C + make + zlib only. Dual-stack v4+v6, serves **HTTP and UDP on port 6969** (exactly Pirate Face's `tracker.pirateface.co:6969` pattern).
- `git clone git://erdgeist.org/opentracker && make`. Chroots, drops privileges, all in RAM (survives restarts because clients re-announce).
- Flags: `-DWANT_ACCESSLIST_WHITE` (infohash allowlist, reload on SIGHUP — use to enforce the SPDX/license gate at the tracker layer), `-DWANT_SYNC_LIVE` (multi-tracker HA), `WANT_FULLSCRAPE` (gzip'd full scrape, on by default).
- Beerware license. One small VPS tracks a large catalog trivially.
- **No well-maintained pure-Python production tracker exists** (bittracker/pybtracker/Pytt all stale/marginal) — use opentracker, or `bittorrent-tracker` (npm) if WebSocket/browser peers matter (that's what mt's `wss://` trackers are).

## 4. DHT (BEP 5, Mainline)

- Kademlia-style over UDP; KRPC queries `ping/find_node/get_peers/announce_peer`; XOR distance; k-buckets (K=8).
- `announce_peer` requires a token from a recent `get_peers` to the same node; `implied_port=1` uses the UDP source port (critical for NAT + uTP).
- Bootstrap nodes: `router.bittorrent.com:6881`, `router.utorrent.com:6881`, `dht.transmissionbt.com:6881` (configure several; they flake individually). **Do not** put bootstrap routers in torrent files — put your own good nodes in the torrent's `nodes` key instead.
- Cold lookup finds first peers in ~5–60 s; warm table resolves in seconds. With 0 seeds and no webseed, DHT only tells you there are no peers — hence webseeds as the floor.
- WebTorrent browser clients **cannot** join mainline DHT (no UDP in browsers) — hence `wss://` trackers for browser peers.

## 5. PEX (BEP 11)

- `ut_pex` extension message between connected peers: `{added, added.f, added6, dropped}` compact lists, ≤1/min, ≤50 entries. Free peer-list freshness once you reach any swarm member. Treat PEX data as untrusted.

## 6. Magnet best-practice set for a model release

Template (mirrors mt's live catalog magnet):

```
magnet:?xt=urn:btih:<v1-40hex>
     &xt=urn:btmh:1220<v2-64hex>
     &dn=<org--name>
     &xl=<total-bytes>
     &tr=udp://tracker.example.org:6969/announce
     &tr=udp://tracker.opentrackr.org:1337/announce
     &tr=udp://open.demonii.com:1337/announce
     &tr=udp://tracker.openbittorrent.com:6969/announce
     &tr=udp://exodus.desync.com:6969/announce
     &tr=udp://tracker.torrent.eu.org:451/announce
     &tr=udp://open.stealth.si:80/announce
     &tr=wss://tracker.openwebtorrent.com
     &tr=wss://tracker.webtorrent.dev
     &ws=https://<your-r2-mirror>/<org>/<name>/
```

- Both `xt` params (hybrid), your UDP tracker first, public UDP trackers for resilience, `wss://` only if browser peers matter, `ws=` = webseed floor.
- **Also always publish the `.torrent` file URL** in the manifest — a magnet needs one reachable peer/DHT hit for metadata; a `.torrent` + webseed works at zero peers (unmuzzle's rule).

## 7. What each project actually runs

| Project | Discovery |
|---|---|
| Pirate Face | Own tracker `tracker.pirateface.co:6969` (UDP + HTTP) + mainline DHT; strips community-submitted trackers; per-account seeding tracker URLs for points |
| Model Torrent | No own tracker: 6 public UDP trackers + 2 wss trackers + DHT in every magnet; Hetzner VPS seedbox + R2 webseed |
| unmuzzle | `udp://tracker.opentrackr.org:1337/announce` + DHT (aria2c `--enable-dht=true`); R2/HF webseeds |
| drforbin.ai | n/a (index only; site seeds its own listings) |

## 8. NAT traversal

- Seeders behind NAT without mapping can upload only to peers they connect to. Assume **~50% of home seeders are unconnectable**.
- UPnP IGD / NAT-PMP/PCP auto-mapping is on by default in libtorrent/qBittorrent/Transmission — keep it on.
- **uTP (BEP 29)**: UDP transport with LEDBAT low-priority congestion control — kind to home uplinks while seeding; pairs with DHT `implied_port`. Enable on always-on seeders.
- Design implications: seed-by-default CLI; auto port-map with graceful fallback; one always-on VPS seeder + webseed floor; show swarm health but never let stale health block a download.

## Sources

- BEP 3: https://www.bittorrent.org/beps/bep_0003.html
- BEP 5: https://www.bittorrent.org/beps/bep_0005.html
- BEP 11: https://www.bittorrent.org/beps/bep_0011.html
- BEP 15: https://www.bittorrent.org/beps/bep_0015.html
- opentracker: https://erdgeist.org/arts/software/opentracker/
- mt live catalog (magnet format): https://raw.githubusercontent.com/modeltorrent-foundation/mt/main/web/catalog.json
- Pirate Face tracker article: https://pirateface.co/articles/introducing-tracker-and-dht
- DHT bootstrap defaults: https://github.com/webtorrent/bittorrent-dht
