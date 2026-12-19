# Network binding and what it does not cover

Planula is not a VPN, and this page exists so nobody has to guess that.

BitTorrent normally shows your IP to every peer you exchange data with. That is
how the swarm works, and it is not a bug in the transport. What you can do is
decide which interface the traffic leaves from, and know exactly what that does
and does not cover.

## `--bind-interface`

```bash
planula daemon --bind-interface utun3
planula get org/model --bind-interface utun3
```

Both libtorrent settings that matter are set to the device: the listening
socket (`listen_interfaces`) and outgoing connections (`outgoing_interfaces`).
Peers, DHT and UDP trackers therefore leave by that device or not at all — in
libtorrent 2.x, proxy and interface settings are force-always; the maintainer
removed best-effort bypassing.

Three things are switched off in this mode, because each one is a way to be
talked into a socket you did not choose:

- **UPnP and NAT-PMP.** Both ask your router to forward the port, and a router
  that is not on the tunnel will happily forward the tunnel's port to your LAN
  address. Off, unconditionally, with no flag to turn them back on while
  `--bind-interface` is set.
- **LSD.** Local peer discovery multicasts on every interface it can find,
  including the one you did not mean.
- **No `announce_ip`.** Planula never sets one; a tracker is told the address
  your packet arrived from, which is the tunnel's.

**A device that does not exist is an error, not a fallback.** libtorrent does
not fail on a name it cannot resolve — it comes up listening on nothing, and
the first symptom is a download that never starts. Planula checks
`socket.if_nameindex()` before creating the session and refuses, because the
alternative is quietly using the default route, which is the exact leak this
flag exists to prevent.

## What it does not cover

Say it plainly, because the failure mode of privacy tooling is confidence:

- **libtorrent's webseed fetches** are not guaranteed to use the pinned
  interface. Treat them as uncovered.
- **Planula's own HTTP fetches** — catalog, manifest, revocation list, and the
  `upstream-match` metadata request to `huggingface.co` — use the normal route.
  They never contact peers, but they do reveal your IP to whatever host serves
  them. `--no-upstream-check` or `--no-webseed-check` skips the corresponding
  network check when you do not want it to leave the machine.
- **DNS.** Name resolution is the resolver's business, not the socket's. A
  proxy or tunnel that only carries TCP will still leak queries.
- **Anything that is not Planula.** The flag does not touch your browser, your
  shell, or another torrent client.

## By platform

| Platform | What binding costs | What to watch |
|---|---|---|
| Linux | `SO_BINDTODEVICE`; the *userspace* bind in `doctor --egress` needs `CAP_NET_RAW`, libtorrent's own binding does not | Interfaces are names (`wg0`, `tun0`), which do not churn |
| macOS | `IP_BOUND_IF` with the interface index; no extra privilege | `utun*` numbers are reassigned on reconnect — a stale `utun3` may be a different tunnel, or none. The egress check tells you which |
| Windows | The adapter GUID (`{8-4-4-4-12}`) or a name `if_nameindex()` returns | Binding by friendly name is **unverified on Windows**. If the interface does not come up the session refuses instead of using the default route, but the bytes on the wire have not been checked there — run `doctor --egress` before trusting it |

## If you need an enforced boundary

A network namespace or a container is the only thing that actually enforces
"nothing leaves except through the tunnel", because it fails at the routing
layer rather than in application code:

```bash
# Linux: a namespace whose only route is the tunnel
sudo ip netns exec vpnplanula planula daemon --bind-interface wg0
```

```ini
# systemd unit
[Service]
NetworkNamespacePath=/var/run/netns/vpnplanula
ExecStart=/usr/local/bin/planula daemon
```

With Docker, a `gluetun` sidecar and `network_mode: "service:gluetun"` gets the
same property, and Planula's image needs nothing added for it.

## Proxy mode, and why it is not v1

libtorrent supports `socks5://` proxies, and that covers more of the process —
webseeds included — but it forces a compromise Planula does not want to make
silently: Planula would have to resolve the host locally to make its SSRF
decision and then dial the resolved address through the proxy, which is a
different DNS policy from the one the proxy implements. Without UDP ASSOCIATE
support in the proxy (most endpoints, including `ssh -D`), the DHT does not
leak — libtorrent 2.x fails closed with `permission_denied` — but the DHT is
effectively dead, so a proxy-only node is a node that cannot find peers by
itself. That is a documented consequence, not a surprise to discover later.

## What Planula will not build

- **Tunnel management.** `wg-quick` needs root, and route/DNS/teardown
  maintenance across three platforms is a second product. Planula runs without
  privileges, and that is why this codebase can be audited at all.
- **A pure-Python WireGuard.** The standard library has no X25519 and no
  ChaCha20-Poly1305; a hand-rolled data plane would be slow and not
  constant-time. That is the one thing that would genuinely destroy the trust
  story.
- **Tor.** The Tor Project explicitly asks people not to run bulk BitTorrent
  over it.
- **I2P.** libtorrent has SAM support, but no SAM v3.3 DHT, and seeding
  multi-gigabyte models is against the network's bandwidth norms.
- **The phrase "kill switch"** on anything without a namespace behind it. A
  kill switch is a routing property. `--bind-interface` is a socket property.

## Checking it works

```bash
planula doctor --bind-interface utun3 --egress
```

`--egress` contacts a public IP-echo service twice: once on the default route,
once from a socket bound to the device, and reports both addresses. A single
number cannot tell you whether the binding changed anything; the comparison
can.

```
⚠ warn  en0: local 192.168.0.9, leaves as 192.210.25.83 — the address the
         default route leaves from too
  A match proves nothing about a tunnel: this device is the default route, or
  it shares its NAT exit.
```

Two different addresses is the useful answer: the device is carrying this
traffic. It is off by default because it is a network call.

On Linux, binding a socket in userspace needs `CAP_NET_RAW`; `doctor` reports
that rather than pretending the check ran. libtorrent's own binding does not
need it.

## The line we hold

We do not anonymise you. We make sure we never claim to.

A signature in this system is an identity, not a character reference; a bound
socket is a route, not a disguise. Both are worth having precisely because
their limits are written down.
