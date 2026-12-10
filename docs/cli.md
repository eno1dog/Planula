# CLI reference

Every command accepts `--help`. `planula --version` prints the installed version
and exits; `planula doctor` is the first command to run when something is wrong.

```
planula [--version] <command> [options]
```

## Commands

| Command | What it does |
|---|---|
| `keygen` | Create a publisher Ed25519 key at `~/.planula/keys/publisher.json` (mode `600`). |
| `pack` | Hash a model directory or single file, build a hybrid v1+v2 torrent, and write a signed manifest plus `SHA256SUMS` and `verification.json`. |
| `seed` | Seed an already-downloaded payload from a `.torrent` file. Ctrl-C to stop. |
| `get` | Download from a `.torrent`, a magnet URI, or an `org/model` catalog id; verify; land; keep seeding. |
| `verify` | Run the full check suite against a catalog id, a packed directory, or a downloaded directory. |
| `endorse` | Sign a verdict for a verified model and store it in a catalog's `endorsements/`. |
| `daemon` | Run a persistent transfer session with a loopback JSON control API. |
| `status` | Print the daemon's torrents and rates. |
| `stop` | Pause a daemon torrent and save fastresume data. |
| `webseed` | Serve a directory as a range-capable BEP 19 webseed. |
| `web` | Serve the web UI, an embedded daemon, and the catalog itself. |
| `info` | Print torrent or manifest metadata as JSON. |
| `doctor` | Check Python, libraries, disk, HF cache, keys, catalog, daemon, Ollama, and ports. |
| `catalog init` | Create an empty catalog (`index.json`, `manifests/`, `torrents/`, `revoked.json`). |
| `catalog add` | Index a packed model directory into a catalog. |
| `catalog verify` | Verify every catalog entry; exits `1` on any failure. The CI gate. |
| `catalog revoke` | Revoke a publisher key in a catalog. |

## Global options

| Option | Meaning |
|---|---|
| `--version`, `-V` | Print `planula <version>` and exit. |
| `--help` | Command help. |

## `keygen`

```bash
planula keygen
```

Refuses to overwrite an existing key. The key ID is a stable
`ed25519:sha256:…` fingerprint of the public key; that is what other people
pin and what a catalog revokes.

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
| `--description` | `""` | Free text shown in the catalog and web UI. |
| `--v2-only` | off | Pure v2 torrent. Smaller swarm: older clients cannot join. |
| `--allow-restricted` | off | Permit a restricted license, if `LICENSE` and `NOTICE` are in the payload. |

Generates a publisher key on first use if none exists. Output includes the v1
and v2 infohashes and a magnet URI.

## `seed`

```bash
planula seed TORRENT [--save-path DIR] [--bind ADDR] [--port PORT]
```

`--save-path` is the directory that *contains* the torrent's top-level name, not
the model directory itself. For a pack of `./my-model`, the torrent name is
`my-model`, so `--save-path .` works when run beside it.

| Option | Default | Meaning |
|---|---|---|
| `--save-path` | `.` | Directory containing the payload. |
| `--bind` | `0.0.0.0` | Listen interface. Use `127.0.0.1` for a local test. |
| `--port` | `6881` | Peer listen port. |
| `--allow-private-webseeds` | off | Permit loopback/private trackers and webseeds. Testing only. |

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
| `--dest` | `~/.planula/downloads/<org>__<name>` | Download directory. |
| `--manifest` | inferred | Manifest to verify against. Inferred from the catalog or from `manifest.json` next to the torrent. |
| `--peer` | none | Direct peer `host:port`. Repeatable. |
| `--no-seed` | off | Exit after download instead of seeding. |
| `--runner` | `hf` | Landing zone(s): `hf`, `ollama`, `hf,ollama`, `none`. |
| `--accept-new-key` | off | TOFU-pin an unseen publisher key. Without it, a new key is a hard failure. |
| `--allow-pickle` | off | Permit exec-risk files (pickle family). Refused by default. |
| `--timeout` | `1800` | Seconds before giving up. |
| `--catalog` | `$PLANULA_CATALOG` or `~/.planula/catalog` | Catalog directory or `index.json` URL. |
| `--no-daemon` | off | Run inline even when a daemon is reachable. |
| `--daemon-url` | `$PLANULA_DAEMON` | Daemon control URL. |
| `--min-endorsements` | `0` | Require N valid community endorsements before installing. |
| `--allow-private-webseeds` | off | Permit loopback/private webseeds. Testing only. |

Verification happens after the transfer: signature, then every file hash. A
mismatch exits `1` and the bytes are not installed. With a daemon running, the
transfer is delegated and continues after the command exits.

## `verify`

```bash
planula verify TARGET [options]
```

`TARGET` is an `org/model` catalog id, a packed directory (torrent + manifest),
or a directory of downloaded bytes with `--manifest`.

| Option | Default | Meaning |
|---|---|---|
| `--catalog` | `$PLANULA_CATALOG` or `~/.planula/catalog` | Catalog directory or `index.json` URL. |
| `--manifest` | inferred | Manifest for a content directory. |
| `--content` | inferred | Content directory for deep checks. |
| `--json` | off | Machine-readable report. |
| `--no-webseed-check` | off | Skip the HTTP Range probe. |
| `--accept-new-key` | off | TOFU-pin an unseen publisher key. |

Exit codes: `0` pass or warnings only, `1` any failure, `2` bad invocation or
missing target. A check that cannot run is reported as `skip`, never as a pass.

## `endorse`

```bash
planula endorse ORG/MODEL --catalog DIR [--content DIR] [--org NAME] [--note TEXT]
```

Runs the checks, signs `{modelId, revision, checksDigest}` with your key, and
writes the endorsement into the catalog. Publisher self-endorsements do not
count. To contribute it to a shared catalog, open a PR with the new file.

## `daemon`, `status`, `stop`

```bash
planula daemon [--bind 127.0.0.1] [--port 7337] [--listen 0.0.0.0:6881]
planula status [--url http://127.0.0.1:7337]
planula stop TORRENT_ID [--remove] [--url ...]
```

The control API binds to loopback by default. `--listen` is the peer interface
and port. `stop` pauses and saves resume data; `--remove` drops it from the
session. Fastresume data lives under `$PLANULA_HOME/resume/`.

## `web`

```bash
planula web [--catalog DIR] [--port 8080] [--bind 127.0.0.1] [--token TOKEN]
```

Serves the UI, the embedded daemon, and `/catalog/` from the same process.

| Option | Default | Meaning |
|---|---|---|
| `--catalog` | `$PLANULA_CATALOG` or `~/.planula/catalog` | Catalog to serve. Must contain `index.json`. |
| `--downloads` | `~/.planula/downloads` | Where UI downloads land. |
| `--bind` | `127.0.0.1` | Use `0.0.0.0` to share on the LAN. |
| `--port` | `8080` | HTTP port. |
| `--token` | none | Require `X-Planula-Token` on POST actions (`get`, publish). Reads stay public. `PLANULA_TOKEN` is equivalent. |
| `--listen` | `0.0.0.0:0` | BitTorrent interface and port for the embedded daemon. |
| `--allow-private-webseeds` | off | Testing only. |

Anyone can then use your node as their catalog:

```bash
planula get org/model --catalog http://your-host:8080/catalog/
```

## `webseed`

```bash
planula webseed DIRECTORY [--bind 127.0.0.1] [--port 7338]
```

Serves files with HTTP Range support, which BEP 19 requires. For production,
put an object store or nginx in front instead: this command is for self-hosting
and tests.

## `doctor`

```bash
planula doctor [--json]
```

Checks Python, libtorrent and v2 support, PyNaCl, RFC 8785, the state directory,
free disk, the HF cache filesystem, a publisher key, a catalog, a running
daemon, Ollama, and the default ports. Exit code `1` if any check fails;
warnings are optional components and do not fail.

## `catalog`

```bash
planula catalog init DIR
planula catalog add PACKED_DIR --catalog DIR
planula catalog verify CATALOG [--no-webseed-check]
planula catalog revoke KEY_ID --catalog DIR [--reason TEXT]
```

`catalog add` copies the manifest, torrent, and verification report into the
catalog and rewrites `index.json`. Do not edit `index.json` by hand.
`catalog verify` accepts a directory or an `index.json` URL and is the gate used
for catalog pull requests.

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
| `PLANULA_TOKEN` | none | Token required on web POST actions when set (same as `--token`). |
| `HF_HOME` | `~/.cache/huggingface` | Hugging Face cache root for `--runner hf`. |

## Ports

| Port | Protocol | Service |
|---|---|---|
| `6881` | TCP + UDP | BitTorrent peer traffic (uTP on UDP). |
| `7337` | TCP | Daemon control API (loopback only by default). |
| `7338` | TCP | `planula webseed` (loopback by default). |
| `8080` | TCP | `planula web` UI and catalog (loopback by default). |

## Exit codes

| Code | Meaning |
|---|---|
| `0` | Success (warnings allowed). |
| `1` | A check failed, verification failed, or a required service was unreachable. |
| `2` | Bad arguments, missing file, or an unusable catalog. |
