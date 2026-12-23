# CLI reference

Every command accepts `--help`. `planula --version` prints the installed version
and exits; `planula doctor` is the first command to run when something is wrong.
`python -m planula` runs the same CLI when the console script is not on `PATH`
(common in containers).

```
planula [--version] <command> [options]
```

## Commands

| Command | What it does |
|---|---|
| `keygen` | Create a publisher Ed25519 key at `~/.planula/keys/publisher.json` (mode `600`). |
| `keys fingerprint` | Your key's 24-digit safety number, or a pinned org's, for comparing out of band. |
| `init` | First-run setup: a publisher key and a local catalog. Idempotent. |
| `pack` | Hash a model directory or single file, build a hybrid v1+v2 torrent, and write a signed manifest plus `SHA256SUMS` and `verification.json`. |
| `seed` | Seed an already-downloaded payload from a `.torrent` file. Ctrl-C to stop. |
| `get` | Download from a `.torrent`, a magnet URI, or an `org/model` catalog id; verify; land; keep seeding. |
| `verify` | Run the full check suite against a catalog id, a packed directory, a downloaded directory, or a cached `hf://org/model@rev` snapshot. |
| `endorse` | Sign a verdict for a verified model and store it in a catalog's `endorsements/`. |
| `daemon` | Run a persistent transfer session with a loopback JSON control API. |
| `status` | Print the daemon's torrents and rates. |
| `stop` | Pause a daemon torrent and save fastresume data. |
| `webseed` | Serve a directory as a range-capable BEP 19 webseed. |
| `web` | Serve the web UI, an embedded daemon, and the catalog itself. |
| `identity` | Structure and tokenizer digests for a model file or directory, and a comparison of two copies. |
| `info` | Print torrent or manifest metadata as JSON. |
| `doctor` | Check Python, libraries, disk, HF cache, keys, catalog, daemon, Ollama, and ports. |
| `catalog init` | Create an empty catalog (`index.json`, `manifests/`, `revoked.json`); `torrents/` appears on the first `catalog add`. |
| `catalog add` | Index a packed model directory into a catalog. |
| `catalog list` | List a catalog's models with revision, license, size and publisher. |
| `catalog verify` | Verify every catalog entry; exits `1` on any failure. The CI gate. |
| `catalog revoke` | Revoke a publisher key in a catalog. |

## Global options

| Option | Meaning |
|---|---|
| `--version`, `-V` | Print `planula <version>` and exit. |
| `--help` | Command help. |
| `--install-completion`, `--show-completion` | Shell completion for bash, zsh, fish or PowerShell. |

## `keygen`

```bash
planula keygen
```

Refuses to overwrite an existing key. The key ID is a stable
`ed25519:sha256:…` fingerprint of the public key; that is what other people
pin and what a catalog revokes.

## `keys fingerprint`

```bash
planula keys fingerprint            # your own key
planula keys fingerprint --org acme # the key you have pinned for an org
planula keys fingerprint --all      # every pin, with its age
```

Prints the key ID and a 24-digit safety number — six groups of four, about
80 bits — meant to be read aloud or pasted into a chat on a *different* channel
from the one the key arrived on. First contact is unauthenticated by
construction: whatever key the catalog served is the key that gets pinned, so
this number is the only thing that turns the pin into a decision. `--all` also
shows how old each pin is; a pin nobody has re-confirmed in years is a decision
nobody has re-made.

## `pack`

```bash
planula pack CONTENT --name ORG/NAME --license SPDX [options]
```

| Option | Default | Meaning |
|---|---|---|
| `--name` | required | Model id, `org/name`. |
| `--license` | required | SPDX identifier on the allowlist. |
| `--out` | `./<org>__<name>.planula` | Output directory. |
| `--webseed` | none | Webseed root URL. Repeatable. |
| `--base-model` | none | Upstream base model id, recorded in the manifest. |
| `--upstream` | auto | `org/name@<40-hex commit>` — the immutable source revision. Detected automatically when the payload is inside a Hugging Face cache snapshot. |
| `--description` | `""` | Free text shown in the catalog and web UI. |
| `--version` | `1` | Signed release sequence number for this model id. Bump on every release; clients remember the highest seen and refuse rollback. |
| `--expires` | `90d` | Signed freshness lifetime: `<N>d` days from pack time, or an ISO-8601 timestamp with timezone. Verification fails once it passes. |
| `--v2-only` | off | Pure v2 torrent. Smaller swarm: older clients cannot join. |
| `--allow-restricted` | off | Permit a restricted license, if `LICENSE` and `NOTICE` are in the payload. |
| `--allow-check-failures` | off | Exit 0 even when `verification.json` has a failing check. Debugging only. |

Generates a publisher key on first use if none exists. Output includes the v1
and v2 infohashes and a magnet URI. The pack-time check report is printed: a
failing check exits `1` and the pack is left on disk, because a pack that fails
its own suite must not be published. When the manifest claims an `upstream`
revision, that claim is checked against Hugging Face's commit metadata too (see
`verify` below); a mismatch fails the pack.

## `seed`

```bash
planula seed TORRENT [--save-path DIR] [--bind ADDR] [--port PORT]
             [--bind-interface DEVICE] [--no-upnp]
```

`--save-path` is the directory that *contains* the torrent's top-level name, not
the model directory itself. For a pack of `./my-model`, the torrent name is
`my-model`, so `--save-path .` works when run beside it.

| Option | Default | Meaning |
|---|---|---|
| `--save-path` | `.` | Directory containing the payload. |
| `--bind` | `0.0.0.0` | Listen interface. Use `127.0.0.1` for a local test. |
| `--port` | `6881` | Peer listen port. If it is busy libtorrent moves to the next free port; the startup line prints the port actually bound. |
| `--allow-private-webseeds` | off | Permit loopback/private trackers and webseeds. Needed for a LAN mirror; it turns off the outbound SSRF filter for this process. |
| `--no-upnp` | off | Do not ask the router to forward the BitTorrent port. |
| `--bind-interface` | none | Pin libtorrent's listening socket and outgoing connections to one network device (a VPN `utun*`/`wg*`, for example). UPnP, NAT-PMP and LSD are off in this mode, and a device that does not exist refuses the start instead of falling back to the default route. Does not cover webseed or catalog fetches — [what it does and does not cover](privacy.md). |

`seed` exits `2` when `--save-path` does not contain the torrent's top-level
directory, instead of appearing to seed an empty swarm.

## `get`

```bash
planula get SOURCE [options]
```

`SOURCE` is one of:

- an `org/model` id, resolved through `--catalog` or `$PLANULA_CATALOG`;
- a path to a `.torrent` file;
- a `magnet:` URI.

| Option | Default | Meaning |
|---|---|---|
| `--dest` | `$PLANULA_DOWNLOADS/<org>__<name>` (`~/.planula/downloads` when unset) | Download directory. The id folder needs a manifest; a magnet has no id yet, so it lands in `~/.planula/downloads` under the torrent's own name. |
| `--manifest` | inferred | Manifest to verify against. Inferred from the catalog or from `manifest.json` next to the torrent. |
| `--peer` | none | Direct peer `host:port`. Repeatable. |
| `--no-seed` | off | Exit after download instead of seeding. |
| `--runner` | `hf` | Landing zone(s): `hf`, `ollama`, `hf,ollama`, `none`. |
| `--accept-new-key` | off | Accept a **changed** key (rotation). First contact pins automatically; a key that replaces a pinned one is a hard failure without this. |
| `--allow-pickle` | off | Permit exec-risk files (pickle family plus shipped source, scripts and native binaries). Refused by default; the risk is recomputed from each file's extension, not read from the manifest's own flag. |
| `--no-dht` | off | Do not join the DHT. Use only `--peer`, the torrent's trackers and webseeds. Ignored when a daemon runs the transfer. |
| `--timeout` | `0` (no cap) | Absolute seconds before giving up. Off by default: a 70 GB model over a home line has no natural wall-clock limit. A transfer that receives no new bytes for 10 minutes is stopped with a diagnosis instead. |
| `--catalog` | `$PLANULA_CATALOG` or `~/.planula/catalog` | Catalog directory or `index.json` URL. |
| `--no-daemon` | off | Run inline even when a daemon is reachable. |
| `--url`, `--daemon-url` | `$PLANULA_DAEMON` | Daemon control URL. Both spellings are accepted everywhere the flag appears. |
| `--min-endorsements` | `0` | Require N valid community endorsements before installing. |
| `--require-manifest` | off | Exit `1` when the transfer has no signed manifest instead of downloading unverified. For automation that must not accept a bare torrent. |
| `--no-upnp` | off | Do not ask the router to forward the BitTorrent port. UPnP/NAT-PMP is on by default and changes router state for the life of the process. |
| `--bind-interface` | none | Pin libtorrent's listening socket and outgoing connections to one network device (a VPN `utun*`/`wg*`, for example). UPnP, NAT-PMP and LSD are off in this mode, and a device that does not exist refuses the start instead of falling back to the default route. Does not cover webseed or catalog fetches — [what it does and does not cover](privacy.md). |
| `--allow-private-webseeds` | off | Permit loopback/private webseeds. Needed for a LAN mirror; it turns off the outbound SSRF filter. Not applicable to a running daemon — it is refused rather than silently ignored. |

`get` joins the DHT and announces to the torrent's trackers by default, which is
how a download with no direct peer finds a swarm. Pass `--no-dht` for a transfer
confined to explicit peers or a mirror. Nothing about the model or your library
is published; the announce is the torrent's infohash.

Verification happens after the transfer: the signature and signed freshness
(`expires`, plus the pinned per-model high-water `version`), then every file
hash, then the rest of the check suite on the bytes on disk (paths, exec-risk,
formats, sizes, torrent binding). A failure exits `1` and the bytes are not
installed. The webseed floor is not probed here — `planula verify` does that
without holding a finished download hostage. With a daemon running, the
transfer is delegated and continues after the command exits.

`--runner hf` lays the snapshot out repo-relative through the same mapping as
`hf://` verification: the single torrent wrapper is stripped, and a matching
signed `upstream.path` is kept as the subdirectory inside the snapshot. `refs/main`
points at the landing slot so `hf://org/model@main` checks those bytes.

## `init`

```bash
planula init [DIRECTORY] [--no-key]
```

Creates the publisher key (if absent) and an empty catalog at `DIRECTORY`
(default: `$PLANULA_CATALOG` or `~/.planula/catalog`). Running it again is safe:
an existing key or index is never overwritten. `--no-key` is for a node that
only downloads and serves; publishing needs the key.

## `verify`

```bash
planula verify TARGET [options]
```

`TARGET` is an `org/model` catalog id, a packed directory (torrent + manifest),
a directory of downloaded bytes with `--manifest`, or `hf://org/model@rev` for a
snapshot already in the Hugging Face cache (`$HF_HUB_CACHE`, `$HF_HOME/hub`, or
`~/.cache/huggingface/hub`). For `hf://`, `rev` is a 16-hex Planula revision
slot, a 40-hex Hugging Face commit, or a branch name resolved through
`refs/<branch>` (for example `main`). Its manifest comes from `--manifest` or
from `--catalog`; no peer or swarm is needed.

| Option | Default | Meaning |
|---|---|---|
| `--catalog` | `$PLANULA_CATALOG` or `~/.planula/catalog` | Catalog directory or `index.json` URL. Also used to look up the manifest for an `hf://` target when `--manifest` is not given. |
| `--manifest` | inferred | Manifest for a content directory or `hf://` target. |
| `--content` | inferred | Content directory for deep checks. Not used with `hf://` (its snapshot is the content). |
| `--json` | off | Machine-readable report. |
| `--no-webseed-check` | off | Skip the HTTP Range probe. |
| `--no-upstream-check` | off | Skip checking a claimed upstream revision against Hugging Face. |
| `--allow-private-webseeds` | off | Let the probe reach loopback/private webseeds (a LAN mirror). Without it, a manifest pointing at `127.0.0.1` fails the webseed check by design. |
| `--accept-new-key` | off | Accept a changed publisher key (rotation). `verify` runs the same pin check as `get`, so a substituted key fails here too. |
| `--no-pin` | off | Do not read or write the pin store: check the signature and expiry only. A valid signature by a different key passes and rollback memory is not consulted; for audit hosts. |

Deep checks include streaming GGUF structural validation (rejecting malformed
metadata/tensors, wrong quantization block sizes, gaps, non-zero padding, and
trailing payloads), content-magic sniffing for hidden executables and renamed
GGUF/safetensors containers, safetensors dtype/shape/offset validation, strict
JSON parsing (duplicate keys and deep nesting rejected), chat-template scanning
in every `*chat_template*` JSON key, standalone template files and GGUF metadata,
and runtime code-hook detection for `auto_map` / `trust_remote_code`. A missing
template warns; malicious template content, non-string template values, or
active runtime hooks fail the pack.

For a local target with `--manifest`, the directory may be either the download
root containing `<torrent-name>/…` (the manifest's paths) or the payload
directory itself, where the single wrapper directory is stripped safely. Local
payloads reject symlinks outright. An `hf://` snapshot is checked against its
repo-relative paths (using a matching signed `upstream.path` when present), and
a leaf symlink is accepted only when it resolves to a regular file directly in
that cache entry's own `blobs/` directory; parent symlinks, links outside
`blobs/`, links to directories, dangling links and extra files in the signed
tree fail. In both cases the signed SHA-256 digests still have to match.

Exit codes: `0` pass or warnings only, `1` any failure, `2` bad invocation or
missing target. A check that cannot run is reported as `skip`, never as a pass.

### `python -m planula.verify`

```bash
python -m planula.verify TARGET [--content DIR] [--manifest PATH] [--json]
                             [--catalog DIR|URL] [--no-webseed-check]
                             [--no-upstream-check] [--no-pin]
                             [--accept-new-key]
```

The same verification with two dependencies — `pynacl` and `rfc8785` — and no
libtorrent, for hosts where the BitTorrent engine has no wheel (CPython 3.14,
Windows arm64) or where a full install does not belong. It accepts the same
targets: a pack directory, a local download root or payload directory with
`--manifest`, and `hf://org/model@rev` with `--manifest` or `--catalog`.
`torrent-match` cannot run without libtorrent; it is reported as skipped with a
note under the table, not counted as a pass. `--no-pin` leaves the pin store
alone and checks the signature and expiry only, which also means a valid
signature by a different key passes and the per-model rollback high-water mark
is not consulted.
When the manifest names an upstream revision, `upstream-match` asks Hugging
Face for that commit's metadata and compares the signed files: LFS files by
SHA-256 and size, non-LFS files by git blob id when the payload is on disk and
by size only (reported as `warn`) otherwise. An unreachable upstream is a
`skip`, never a pass; a mismatch is a `fail`.

`scripts/verify_smoke.py` builds a synthetic signed download and HF cache
snapshot and runs `--module` (or a `--bin` executable) against local and
`hf://` targets plus a tampered copy. CI and the release workflow use it to
exercise the standalone module and every release binary.

For common `hf://` cache, ref, and manifest errors, see
[Troubleshooting](troubleshooting.md#hf-verification-cannot-find-the-snapshot).

## `endorse`

```bash
planula endorse ORG/MODEL --catalog DIR [--content DIR] [--org NAME] [--note TEXT]
               [--no-webseed-check]
```

Runs the checks, signs `{modelId, revision, manifestDigest, checksDigest,
identityDigest}` with your key, and writes the endorsement into the catalog.
You need a publisher key already (`planula keygen`); `endorse` will not mint
one, because a gate that creates the keys it counts is not a gate. Publisher self-endorsements do not count — "self"
is the key ID computed from the public key, so omitting `publisher.keyId` does
not hide it. To contribute an endorsement to a shared catalog, open a PR with
the new file.

| Option | Default | Meaning |
|---|---|---|
| `--content` | the matching download, if present | Content directory for the deep checks and the identity card. Required in effect: an endorsement is a claim that the payload hashes to the signed manifest and has the structure the endorser read, so a run with no bytes on disk is refused rather than signed. |
| `--org` | `community` | Name recorded on the endorsement. |
| `--note` | empty | Free text, e.g. `ran on M3 Max, outputs sane`. |
| `--no-webseed-check` | off | Skip the HTTP Range probe. |

## `daemon`, `status`, `stop`

```bash
planula daemon [--bind 127.0.0.1] [--port 7337] [--listen 0.0.0.0:6881]
               [--downloads DIR] [--bind-interface DEVICE] [--allow-private-webseeds]
               [--no-dht] [--no-token] [--no-upnp]
planula status [--json] [--url http://127.0.0.1:7337]
planula stop TORRENT_ID [--remove] [--url ...]
```

`get`, `status` and `stop` all accept `--url` and `--daemon-url`, so there is
one way to point at a daemon on another port.

| Option | Default | Meaning |
|---|---|---|
| `--bind` | `127.0.0.1` | Control API interface. |
| `--port` | `7337` | Control API port. |
| `--listen` | `0.0.0.0:6881` | Peer interface and port. |
| `--bind-interface` | none | Pin libtorrent's listening socket and outgoing connections to one network device (a VPN `utun*`/`wg*`, for example). UPnP, NAT-PMP and LSD are off in this mode, and a device that does not exist refuses the start instead of falling back to the default route. Does not cover webseed or catalog fetches — [what it does and does not cover](privacy.md). |
| `--downloads` | `$PLANULA_DOWNLOADS` or `~/.planula/downloads` | Root the daemon may write to; other paths are refused. |
| `--allow-private-webseeds` | off | Permit loopback/private trackers and webseeds. Needed for a LAN mirror; it turns off the outbound SSRF filter for this process. |
| `--no-dht` | off | Do not join the DHT. Trackers and direct peers still work. |
| `--no-upnp` | off | Do not ask the router to forward the BitTorrent port. |
| `--no-token` | off | Do not require the control token on a loopback bind. Refused off loopback. |

The control API binds to loopback by default. `--listen` is the peer interface
and port. The control token is generated on first use into
`$PLANULA_HOME/daemon.token` (mode `0600`) and reused across restarts; the CLI
reads the same file, so it authenticates without any flag. Off loopback a token
is always required. `stop` pauses and saves resume data; `--remove` drops it
from the session. Fastresume data lives under `$PLANULA_HOME/resume/`.

`status` prints the first 12 characters of each torrent id; `stop` accepts that
prefix, because retyping 40 hex characters is not a thing anyone does. A prefix
matching more than one torrent is refused with the candidates listed. `status
--json` prints the daemon's response unchanged, for scripts.

Asking for a torrent the node already has attaches to it: same id, same path,
no second copy, and `planula get` says so. A `get` after `planula stop` resumes
the paused transfer from its existing pieces. If the node holds that torrent at
a different destination, the daemon refuses instead of making a duplicate and
names the path it already uses.

A daemon bound off loopback always requires `$PLANULA_HOME/daemon.token` (mode
`0600`), generated on first use; `status`, `stop` and a CLI `get` send it
automatically. The token is one shared secret, so it is attached only to
loopback, to the node named in `$PLANULA_DAEMON`, or over TLS — `--url
http://other-host:7337` does not leak it in cleartext, and set `PLANULA_DAEMON`
to that node if you mean to control it. A redirect from the control API is
refused rather than followed with the token attached. On loopback it requires
the token if the file already exists, which keeps a local UI and the CLI
consistent. `--no-token` is refused off loopback and warns on it.

## `web`

```bash
planula web [--catalog DIR] [--port 7339] [--bind 127.0.0.1]
            [--downloads DIR] [--token TOKEN | --no-token]
            [--listen 0.0.0.0:6881] [--bind-interface DEVICE]
            [--allow-private-webseeds] [--no-dht] [--no-upnp]
```

Serves the UI, the embedded daemon, and `/catalog/` from the same process.

The peer session starts with the process, so opening the UI joins the public DHT
and the torrents' trackers even before you download anything. That is how a
download with no direct peer finds a swarm; it is also outbound traffic from the
machine. `--no-dht` keeps discovery to trackers and explicit `--peer` addresses.
Nothing about your library is published: the announce is the torrent's infohash.

| Option | Default | Meaning |
|---|---|---|
| `--catalog` | `$PLANULA_CATALOG` or `~/.planula/catalog` | Catalog to serve. Must contain `index.json`. |
| `--downloads` | `$PLANULA_DOWNLOADS` or `~/.planula/downloads` | Where UI downloads land. |
| `--bind` | `127.0.0.1` | Use `0.0.0.0` to share on the LAN. |
| `--port` | `7339` | HTTP port. |
| `--token` | generated | Require `X-Planula-Token` on writes. A token is generated into `$PLANULA_HOME/web.token` (mode `0600`) on first use and reused across restarts, because a loopback bind is still reachable through a proxy; the startup line prints the path, and the value only on a TTY. `PLANULA_TOKEN` or `--token` overrides it. Reads stay public. |
| `--no-token` | off | Disable write authentication. Prints a warning, is refused on a bind other machines can reach, and is mutually exclusive with `--token`. |
| `--listen` | `0.0.0.0:6881` | BitTorrent interface and port for the embedded daemon. |
| `--bind-interface` | none | Pin libtorrent's listening socket and outgoing connections to one network device (a VPN `utun*`/`wg*`, for example). UPnP, NAT-PMP and LSD are off in this mode, and a device that does not exist refuses the start instead of falling back to the default route. Does not cover webseed or catalog fetches — [what it does and does not cover](privacy.md). |
| `--allow-private-webseeds` | off | Permit loopback/private webseeds, which a LAN mirror needs. Refused on a bind other machines can reach: it disables the private-address guard for every download and probe the node makes, including ones a visitor starts. |
| `--no-dht` | off | Do not join the DHT. |
| `--no-upnp` | off | Do not ask the router to forward the BitTorrent port. |

Anyone can then use your node as their catalog:

```bash
planula get org/model --catalog http://10.0.0.5:7339/catalog/
```

A catalog URL must name an address, not a name that resolves to one: a
hostname's DNS answer is the name owner's choice, not yours, so
`http://seedbox:7339/catalog/` is refused while `http://10.0.0.5:7339/catalog/`
and `http://localhost:7339/catalog/` work. Add a hosts entry is not enough —
the point is that only what you typed counts.

## `webseed`

```bash
planula webseed DIRECTORY [--bind 127.0.0.1] [--port 7338]
```

Serves files with HTTP Range support, which BEP 19 requires. For production,
put an object store or nginx in front instead: this command is for self-hosting
and tests.

The server applies the same Host allowlist as the rest of the node, so a page
that rebinds its own domain to your address gets `421`. To serve a public name,
list it in `PLANULA_ALLOWED_HOSTS`; an IP literal always works.

## `doctor`

```bash
planula doctor [--json] [--bind-interface DEVICE] [--egress]
```

Checks Python, libtorrent and v2 support, PyNaCl, RFC 8785, Typer, Rich, the installed
`planula` entry point (by running it), the state directory, free disk, the HF
cache filesystem, a publisher key, a catalog, a running daemon, Ollama, and the
default ports. Exit code `1` if any check fails;
warnings are optional components and do not fail.

`--bind-interface` adds a check that the device exists. `--egress` contacts a
public IP-echo service from a socket bound to that device and reports the
address your traffic leaves from; it is opt-in because it is a network call,
and it says so when the interface is also the default route, because matching
numbers then prove nothing.

## `catalog`

```bash
planula catalog init DIR
planula catalog add PACKED_DIR --catalog DIR [--replace]
planula catalog list [CATALOG | --catalog CATALOG] [--json]
planula catalog verify CATALOG [--no-webseed-check] [--no-upstream-check]
                           [--allow-private-webseeds]
planula catalog revoke KEY_ID --catalog DIR [--reason TEXT]
```

`catalog list` reads any catalog, local or served over HTTP, and marks entries
whose publisher key is revoked. `--json` prints the index unchanged, for
scripts.

`catalog add` verifies the signature and the revision *before* it indexes
anything, then copies the manifest, torrent, and verification report into the
catalog and rewrites `index.json`. Re-adding the same revision is a no-op;
re-publishing a different payload under the same id needs `--replace`, which is
how you say "yes, replace the entry" out loud. Do not edit `index.json` by hand.

`catalog verify` accepts a directory or an `index.json` URL and is the gate used
for catalog pull requests. `--allow-private-webseeds` exists for a catalog that
points at a local test webseed; it is never the default, because a manifest is
untrusted input.

## `identity`

```bash
planula identity MODEL_DIR [--json] [--compare OTHER_DIR]
```

Reads the container and prints two digests per model file: one over every
tensor's name, shape and type plus the declared architecture, and one over the
tokenizer vocabulary and merges. For safetensors the vocabulary comes from a
`tokenizer.json` beside the weights; for GGUF it is in the file.

`--compare` reports `same`, `different` or `unknown`, and the third answer is
load-bearing. A GGUF and a `tokenizer.json` spell one vocabulary two ways, so
their digests are tagged with the spelling and are not compared against each
other; files on the two sides with no name in common are not compared either
(two single files given explicitly are paired anyway, because that is what
naming two files means). `unknown` is "not compared", never "equal".

This is the check that still works when the hash is the thing you doubt. A
`different` verdict is a fact — these are not the same model, whatever the file
names say. A `same` verdict is not proof: a re-quantisation looks exactly like
that, and so does a different fine-tune of the same base. It takes about half a
second for a 300 MB file and needs no reference database.

## `info`

```bash
planula info manifest.json
planula info model.torrent
```

Prints the parsed metadata as JSON.

## Environment variables

| Variable | Default | Used by |
|---|---|---|
| `PLANULA_HOME` | `~/.planula` | State root: keys, downloads, daemon, default catalog. |
| `PLANULA_CATALOG` | `$PLANULA_HOME/catalog` | Default catalog for `get`, `verify`, `catalog`, and `web`. |
| `PLANULA_DAEMON` | `http://127.0.0.1:7337` | Daemon URL for `status`, `stop`, and `get`. |
| `SOURCE_DATE_EPOCH` | unset | Unix seconds to stamp `createdAt` and the pack report with, so `pack` is reproducible. Two packers, one set of signed bytes. |
| `PLANULA_DOWNLOADS` | `$PLANULA_HOME/downloads` | Default download root for `get`, `daemon` and `web`; `--dest`/`--downloads` win. A `--dest` outside the daemon's root is refused. |
| `PLANULA_TOKEN` | generated | Token required on web writes when set (same as `--token`). Unset: read from (or created in) `$PLANULA_HOME/web.token`. |
| `PLANULA_ALLOWED_HOSTS` | `localhost`, `127.0.0.1`, `::1`, the machine hostname, the bind address | Extra `Host` values the web/daemon will answer, comma-separated. Set it when you put a proxy in front. |
| `HF_HOME` / `HF_HUB_CACHE` | `~/.cache/huggingface` | Hugging Face cache root for `--runner hf` and `hf://` verification snapshots; `HF_HUB_CACHE` wins when both are set. |

## Ports

| Port | Protocol | Service |
|---|---|---|
| `6881` | TCP + UDP | BitTorrent peer traffic (uTP on UDP). |
| `7337` | TCP | Daemon control API (loopback only by default). |
| `7338` | TCP | `planula webseed` (loopback by default). |
| `7339` | TCP | `planula web` UI and catalog (loopback by default). |

## Exit codes

| Code | Meaning |
|---|---|
| `0` | Success (warnings allowed). |
| `1` | A check failed, verification failed, or a required service was unreachable. |
| `2` | Bad arguments, missing file, an unusable catalog, or a safety refusal (`get` on a key rotation, pickle payload, malformed manifest, or daemon refusal). |
