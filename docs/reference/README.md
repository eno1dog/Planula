# Design notes

Background research behind the current design. These are notes, not
specifications: where a number or a price appears, it was true when the note was
written, and the code is the authority.

| File | What it covers |
|---|---|
| [BitTorrent v2 and libtorrent](01-bittorrent-v2-and-libtorrent.md) | BEP 52 internals, hybrid torrents, piece sizing, magnets, webseeds, client support, the libtorrent Python API |
| [Trust and manifests](02-trust-and-manifests.md) | Canonical JSON (JCS), Ed25519, key pinning, pickle safety, the Hugging Face cache layout, the manifest schema |
| [Discovery, trackers, DHT](03-discovery-tracker-dht.md) | Tracker protocols, DHT, PEX, magnet fields, NAT traversal |
| [Competitive landscape](04-competitive-landscape.md) | How other model-distribution tools work and where they stop |
| [Local runner integration](05-local-runner-integration.md) | Ollama, LM Studio, llama.cpp and transformers: how a verified download lands in each |
| [Legal and licensing](06-legal-and-licensing.md) | Licence terms for Apache-2.0, MIT, Llama, Gemma and Qwen content, and what a host is responsible for |
| [Seeding economics](07-seeding-economics.md) | Storage and egress pricing, the cost of running a webseed, home-bandwidth math |
| [M0 playbook](08-m0-playbook.md) | The original two-terminal spike: steps, code, exit criteria |
| [M0 results](09-m0-results.md) | What the spike actually did: transfer evidence, independent-client interop, libtorrent findings |

The project's own guarantees are in the [trust model](../trust-model.md); the
reasoning about what Planula does and does not protect you from belongs there.
