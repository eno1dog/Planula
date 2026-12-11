# Run a node

A Planula node is a catalog plus, usually, a transfer process. You can run it on
a laptop, a NAS, or a VPS. Nothing here needs an account with us, because there
is nothing of ours to have an account with.

## The pieces

| Process | Port | What it does |
|---|---|---|
| `planula web` | `7339` | Web UI, catalog over HTTP, and an embedded daemon |
| `planula daemon` | `7337` (control), `6881` (peers) | Headless transfers and seeding |
| `planula webseed` | `7338` | Range-capable BEP 19 payload server |
| `planula seed` | `6881` | One torrent, one process |

`web` and `daemon` both want the peer port, so run one or the other. `web` is
the friendly option: it already contains a daemon.

These defaults stay clear of a torrent client. qBittorrent serves its Web UI on
`8080` and announces from `6881`, so Planula's UI is on `7339` and a second
process simply takes the next peer port — libtorrent reports which one it
bound, and both commands print it. Nothing has to be configured out of the way;
see [Troubleshooting](troubleshooting.md#port-already-in-use) if you want to
pin it anyway.

The control API binds to `127.0.0.1`. The peer port and the web port are the
ones that face the network.

Both `web` and `daemon` listen for peers on `0.0.0.0:6881` by default (override
with `--listen`); that is the port peers must be able to reach. Their control
surface — the web UI's write routes and the daemon's JSON API — is a separate
thing: it refuses a `Host` header it does not expect, requires
`Content-Type: application/json` on writes, and rejects cross-origin requests, so
a page you happen to visit cannot drive your node.

## Where to run it

| Host | Good for | Watch out |
|---|---|---|
| **VPS** (Hetzner, Netcup, OVH) | The real answer for a seeding node: flat price, generous egress, a public IPv4, and full control of TCP/UDP 6881. | You own TLS renewal (Caddy handles it) and updates. |
| **Home box / NAS + Caddy** | A personal mirror and the "anyone can self-host" demo. | Residential upload is the bottleneck. CGNAT blocks inbound peers; DHT still works outbound. Do not tunnel 6881 — peer traffic is not HTTP. |
| **Object storage** (R2/S3/B2) | Catalog JSON and webseed payloads. R2 has zero egress fees. | No daemon, no swarm participation — just a fast floor. |
| **App platforms** (Fly.io, Railway) | A read-only catalog demo. | They meter egress, and only HTTP(S) is proxied; arbitrary TCP/UDP peer traffic needs a dedicated IPv4, and uTP/UDP is effectively unavailable. **Do not seed from them.** |

Rule of thumb: swarm node → VPS; static mirror → R2; demo → app platform.

The peer session starts with the process: `planula web` and `planula daemon` join
the public DHT and the torrents' trackers as soon as they run, before anyone
downloads. A static mirror does neither. On a host where that outbound traffic is
not welcome, start the node with `--no-dht` and give clients a `--peer` address.

## Compose, the short path

```bash
git clone https://github.com/eno1dog/Planula
cd Planula
docker compose up -d
open http://localhost:7339
```

The default service builds the web node. Two optional profiles:

```bash
docker compose --profile seed up -d     # add a webseed on :7338
docker compose up -d daemon             # headless daemon instead of web
```

Data lives in the `planula-data` volume: keys, catalog, downloads, HF cache, and
fastresume. `planula-models` is a read-only payload volume for the webseed.

Put TLS in front before exposing this to the internet. `packaging/Caddyfile` is
a working reverse-proxy example with security headers and range-friendly
proxying.

## Without Docker

```bash
uv tool install git+https://github.com/eno1dog/Planula   # until 0.1.0 is on PyPI

export PLANULA_HOME=/srv/planula
planula catalog init "$PLANULA_HOME/catalog"
planula web --catalog "$PLANULA_HOME/catalog" --bind 0.0.0.0 --port 7339
# write token: /srv/planula/web.token (0600)
```

The write token is generated on first use and kept in
`$PLANULA_HOME/web.token` (mode `0600`) on every bind, not just off loopback:
behind Caddy the process still binds `127.0.0.1` and is still publicly
reachable. Restarts do not invalidate the browser session. Paste it into the
UI's **this node** panel; the browser stores it locally and shows an unlock
banner when a write is refused. `--token` (or `$PLANULA_TOKEN`) replaces the
generated value — use that when the token is provisioned by a secret manager
rather than read off disk. `--no-token` disables write auth with a warning and
is for a throwaway local instance only.

Then use Caddy or nginx for TLS. The token protects the write actions
(download, publish, verify, endorse, stop). Catalog reads are public by design:
that is what makes the node useful to other people.

## systemd

Unit files live in `packaging/systemd/`:

| Unit | Purpose |
|---|---|
| `planula-daemon.service` | Persistent transfer session, no UI |
| `planula-web.service` | UI + catalog + embedded daemon |
| `planula-webseed.service` | Serve `/srv/planula/models` over HTTP |
| `planula-seed@.service` | One seeder per torrent, templated |

```bash
sudo install -m 0644 packaging/systemd/planula-web.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now planula-web
journalctl -u planula-web -f
```

They assume a `planula` system user and `/var/lib/planula` as state. Create both
first:

```bash
sudo useradd --system --home /var/lib/planula --shell /usr/sbin/nologin planula
sudo install -d -o planula -g planula -m 0700 /var/lib/planula
```

The units are hardened (`ProtectSystem=strict`, `ProtectHome=true`,
`NoNewPrivileges`, a restricted address-family list) and keep the control API on
loopback. If you change a flag, change the unit in the same commit.

A proxied deployment needs two settings that the unit only points at. Put them
in `/etc/planula/web.env` (mode `0600`, loaded by `EnvironmentFile=`):

```bash
PLANULA_TOKEN=<openssl rand -hex 16>
PLANULA_ALLOWED_HOSTS=planula.example.com
```

`PLANULA_ALLOWED_HOSTS` is not optional behind Caddy or nginx: the node sees
`Host: 127.0.0.1` from the proxy otherwise, rejects the forwarded public name,
and answers `421 Misdirected Request` to every request. Without
`PLANULA_TOKEN` the node generates `/var/lib/planula/web.token` (mode `0600`) on
first start; read it once to paste into the UI. Do not use `--no-token` behind a
proxy.

## What to back up

| Path | Why |
|---|---|
| `$PLANULA_HOME/keys/publisher.json` | Your signing identity. Not recoverable. |
| `$PLANULA_HOME/catalog/` | Index, manifests, torrents, revocations, endorsements. |
| `$PLANULA_HOME/known_publishers.json` | Your TOFU pins. Losing this weakens trust on next use. |
| `$PLANULA_HOME/revocations.json` | Revocations already seen, per catalog. Losing it forgets them. |
| `$PLANULA_HOME/resume/` | Fastresume data. Nice to keep, safe to lose. |

Model payloads are reproducible from the swarm and the webseed; do not back
them up unless you are the only seeder.

## Sizing

- **Catalog + keys**: megabytes.
- **Downloads**: the models you fetch, plus the HF cache. Hardlink landing
  means no duplicate bytes when both are on the same filesystem.
- **Seeding**: upload bandwidth, not disk. A 70 GB model seeded at 20 Mbit/s
  moves roughly 9 GB/hour at full tilt.

`planula doctor` warns below 5 GB free and tells you whether the HF cache is on
the same filesystem as `PLANULA_HOME`. Put them together if you want zero-copy
landing; otherwise Planula copies and the cache doubles.

## Publishing a catalog to other people

Point clients at the catalog URL:

```bash
planula get org/model --catalog https://catalog.example.com/catalog/
```

The URL must serve `index.json` and the relative paths it names. Any static host
works. If you mirror someone else's catalog, keep `revoked.json` and
`endorsements/` in sync: a mirror that drops revocations is worse than no
mirror.

Do not present a self-hosted instance as the official catalog. The metadata is
CC0 so mirrors are equal citizens; the name is not.

## Mirroring a catalog

Git is the source of truth: `index.json`, manifests, torrents, revocations, and
endorsements are diffable and reviewable. Serve a clone, or sync it to object
storage. A mirror is just a faster pipe; the manifest signatures remain the
trust root.

```bash
# R2 (or S3/B2) via rclone; zero egress on R2
rclone sync ./catalog r2:planula-catalog \
  --checksum --fast-list \
  --header-upload "Cache-Control: public, max-age=300"

# payloads that manifests point at as webseeds
rclone copy ./models r2:planula-models \
  --checksum --transfers 8 --multi-thread-streams 4 \
  --header-upload "Cache-Control: public, max-age=31536000, immutable"
```

Keep `revoked.json` and `endorsements/` in the same sync. A mirror that drops
revocations is worse than no mirror. Optionally cut an immutable snapshot on
each release:

```bash
tar --zstd -cf catalog-$(date -u +%Y.%m.%d).tar.zst catalog
sha256sum catalog-*.tar.zst > SHA256SUMS.txt
gh release create "catalog-$(date -u +%Y.%m.%d)" ./*.tar.zst SHA256SUMS.txt \
  --repo <your-org>/<your-catalog-repo> --generate-notes
```

Serving the catalog over IPFS is fine (a few hundred KB of JSON); do not put
weights on IPFS. The torrent swarm already does that job better.

## Updating

```bash
uv tool install --force git+https://github.com/eno1dog/Planula   # until 0.1.0 is on PyPI
# or: docker compose pull && docker compose up -d
planula doctor
systemctl restart planula-web     # systemd installs
```

Read the changelog before a minor bump. Pre-1.0, a minor release may change the
manifest schema; the changelog says when it does.

## Security posture

- Keep the token out of shell history and unit files: use an `EnvironmentFile`
  with mode `600`.
- Do not expose `7337` (daemon control) to the network. It requires
  `$PLANULA_HOME/daemon.token`, but the API can write anywhere in the download
  root, so loopback is still the right bind.
- Terminate TLS before the web port. There is no built-in TLS.
- Run as a dedicated user with no shell. The systemd units already assume one.
- Treat a catalog you mirror as untrusted input: run `catalog verify` on it
  before serving it, and never edit a manifest by hand.
