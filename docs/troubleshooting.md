# Troubleshooting

Run `planula doctor` first. It checks the things that account for most failures:
Python version, libtorrent and v2 support, PyNaCl, RFC 8785, disk space, the HF
cache filesystem, keys, catalog, daemon, Ollama, and the default ports.

```bash
planula doctor
planula doctor --json | jq
```

Exit code `1` means at least one check failed. Warnings are optional components
and do not stop a download.

## Install fails on Python 3.14

libtorrent does not publish cp314 wheels or a source distribution, so the
resolver fails. Planula declares `>=3.11,<3.14` for exactly this reason.

Use Python 3.13:

```bash
uv python install 3.13
uv tool install --python 3.13 git+https://github.com/eno1dog/Planula
```

Do not pin Python to an older version on the project's behalf unless you know
the platform has wheels. Windows arm64 and Linux armv7 also have no libtorrent
wheels.

## `No module named libtorrent`

The wheel did not install, or you are running a different interpreter than the
one that has it.

```bash
python -c "import libtorrent, sys; print(libtorrent.__version__, sys.executable)"
planula doctor
```

If you installed with `uv tool`, the tool's environment is separate from your
project venv. Reinstall the tool:

```bash
uv tool install --force --python 3.13 git+https://github.com/eno1dog/Planula
```

## `upstream-match` failed, warned, or skipped

`upstream-match` compares a signed manifest's `upstream` revision with Hugging
Face's metadata for that commit.

- **`skip` with "no upstream revision claimed"** — the manifest has no
  `upstream` field, so there is nothing to check. Local directories pack without
  one; pass `--upstream org/name@<commit>` when packing to record it.
- **`skip` with "could not reach huggingface.co"** — the lookup is a network
  call through the SSRF-filtered fetch path. Offline verification still checks
  everything else; the claim stays unverified.
- **`warn` with "matched by size only"** — non-LFS files (config JSON,
  tokenizer files) are in git, and Hugging Face reports their git blob id rather
  than a SHA-256. Pass the content directory so the local file can be hashed and
  compared; with `planula verify ./downloads --content ./downloads` it is
  checked, otherwise only the size is compared.
- **`fail`** — a file is missing from the claimed commit, or its SHA-256, git
  blob id, or size differs. That is either a wrong `upstream` value or a payload
  that is not the revision it claims; do not redistribute it under that claim.

## `hf://` verification cannot find the snapshot

`planula verify hf://org/model@rev` and `python -m planula.verify hf://...`
read only the local Hugging Face cache. Exit `2` means the target or manifest
could not be resolved, not that a check failed.

- **`no Hugging Face cache entry for ...`** — the cache root is not the one
  that holds the model. Set `HF_HUB_CACHE` (wins) or `HF_HOME` (the hub is
  `$HF_HOME/hub`); the default is `~/.cache/huggingface/hub`. Fetch or land the
  model there first with `planula get ... --runner hf`.
- **`hf:// branch ... is not in the cache`** — `refs/<branch>` is missing. Use
  `main` after a `get --runner hf`, or pass the exact 16-hex slot or 40-hex
  commit. `refs/` and the ref file must not be symlinks.
- **`HF cache snapshot not found ...`** — the ref points at a revision slot
  with no snapshot directory. A 16-hex slot is Planula's own revision id, not a
  git commit prefix; pass the matching slot or use the branch ref.
- **`snapshot slot ... does not match manifest revision ...`** — a 16-hex
  target names one Planula revision but `--manifest` is for another. Use the
  manifest for that revision, or target the branch or 40-hex commit.
- **`symlink ...` / `symlink points outside the cache blobs directory`** — an
  HF snapshot is trusted only for its normal layout: leaf symlinks resolving to
  regular files directly in that model entry's `blobs/` directory. Symlinked
  cache entry, refs, or snapshots directories, parent symlinks, dangling links,
  directory links, and links outside `blobs/` all fail. Let a fresh
  `planula get --runner hf` land those files instead of restructuring the cache
  by hand.
- **`no manifest for hf://...`** — pass `--manifest <manifest.json>` or a local
  `--catalog` that contains the model. `--manifest` needs no peer or catalog.
- **`hf://` target parse error** — it must be `hf://org/model@rev` where `rev`
  is a 16-hex Planula revision, a 40-hex Hugging Face commit, or a safe branch
  name. Path-like refs (`../main`, `a/b`) are refused.
- **A landed snapshot is missing under `upstream.path`** — `get --runner hf`
  now uses the same repo-relative mapping as `hf://` verification, including a
  matching signed `upstream.path`. Re-run the landing on an older cache entry.

## `install.sh` fails

- **`checksum mismatch`** — the downloaded archive does not match the digest in
  `SHA256SUMS.txt`; the script refuses to install. Retry the download, and if it
  repeats, treat the mirror or network path as suspect.
- **`gh attestation verify failed`** — the archive's build provenance did not
  verify against the repository. Do not install it; report it as a security
  issue.
- **macOS refuses to run the binary** — Gatekeeper quarantines some downloads.
  For a manual zip, `xattr -d com.apple.quarantine ./planula`; a file fetched by
  `install.sh` with `curl` normally carries no quarantine flag.
- **`SHA256SUMS.txt has no entry`** — the release asset name and platform do not
  match; check `uname -s` / `uname -m` and whether the release published that
  archive.

## Zero peers, forever

Zero peers is usually reachability, not a dead swarm.

1. **Check the torrent is alive.** Does `planula status` show any peers? Is a
   seeder or webseed configured?
2. **Check the port.** The default is `6881` TCP and UDP. Forward it on your
   router if you want incoming peers. A node behind CGNAT or a corporate
   firewall may only make outgoing connections, which still works if a seeder
   or webseed is reachable.
3. **Try a direct peer.** On a LAN, bypass discovery and DHT:

   ```bash
   planula get model.torrent --peer 192.168.1.10:6881
   ```

4. **Check the webseed.** A magnet cannot fetch metadata from a webseed; BEP 19
   serves pieces. Use the `.torrent` from the catalog, or pass the file
   directly.

If a public tracker is unreachable, DHT and PEX may still find peers. A swarm
with only a webseed needs the `.torrent`; that is why catalogs serve both.

## Webseed returns 403, 404, or ignores Range

BEP 19 requires HTTP Range support. A host that returns the whole file for a
`Range` request is not usable as a webseed, and Planula's probe will fail.

- Check the URL root. It must be the directory that contains the torrent's
  top-level name, not the model directory itself:

  ```
  https://cdn.example.com/models/my-model/weights.gguf
  ```

- Test it directly:

  ```bash
  curl -r 0-1023 -o /dev/null -w '%{http_code} %{size_download}\n' \
    https://cdn.example.com/models/my-model/weights.gguf
  ```

  Expect `206` and `1024`. A `200` with the full size means Range is ignored.

- Object stores need the right content type and public read policy. Some CDNs
  cache a full response and then answer Range from cache incorrectly; purge it.

Use `planula verify --no-webseed-check` only when you deliberately do not care
about the webseed, for example offline CI.

## `publisher key mismatch`

A manifest is signed by a different key than the one pinned for that publisher.
This is the TOFU check doing its job.

- If the publisher really rotated keys, confirm it out of band (a signed
  announcement, a release note, a fingerprint on their site) before accepting.
- A brand-new publisher does not produce this error: the first key you see is
  pinned automatically (that is what "trust on first use" means). This message
  only appears when a pinned key *changed*.
- If you did not expect a change, stop. Do not delete
  `known_publishers.json` to make the error go away; that discards the evidence.

The pin store is `$PLANULA_HOME/known_publishers.json`. Back it up.

## `publisher key revoked`

The catalog's `revoked.json` contains the key that signed this manifest. `get`
and `verify` refuse. There is no override by design. Use a catalog that has a
valid, newer release, or contact the publisher.

## `refusing exec-risk file`

The payload contains an executable-risk file: a pickle-family file (`.bin`,
`.pt`, `.pkl`, …), shipped source/script (`.py`, `.sh`, `.ps1`, …), or native
binary/archive (`.so`, `.exe`, `.whl`, …), any of which can execute code when
loaded or imported. Planula refuses by default. `--allow-pickle` exists for
people who understand the payload; it is not a fix for a model you do not trust.

Prefer a safetensors or GGUF release. If none exists, treat the download as
running untrusted code.

## `verification FAILED`

A file is missing, the size is wrong, or the SHA-256 does not match the signed
manifest. The bytes are not installed.

- Re-run `planula verify <dir> --manifest <manifest.json>` to see which file.
- Delete the bad file and resume. Fastresume checks existing pieces, so a
  re-`get` is not necessarily a full re-download.
- If it fails again from multiple sources, the manifest or the payload is wrong.
  Report it; that is a supply-chain issue, not a slow download.
- If `gguf-format` fails with `trailing bytes`, `non-zero … padding`, or an
  offset error, the file is not a canonical GGUF: it may be truncated, contain
  hidden data between tensors, or carry an appended script/archive/polyglot.
  Re-download from a verified source; do not load it with a GGUF runtime.
- If `content-magic` fails, a file contains executable/archive/pickle/script
  magic, or a GGUF/safetensors container renamed to skip its structural check.
  Rename it to its real extension and fix the source pack; do not extract or
  run it.
- If `safetensors-format` fails on shape/dtype/offset math or gaps, the header
  and data area disagree — likely a hostile or broken header. Re-download from
  a verified source.
- If `json-format` fails with `duplicate JSON key` or `nesting`, the config is
  ambiguous or a recursion bomb; do not trust a loader's reading of it.

## `chat-template` or `runtime-hooks` failed

- **`malicious chat template in ...`** — a template in any `*chat_template*`
  JSON key (or referenced path), standalone template file, or GGUF metadata
  contains a dunder/SSTI gadget, unknown Jinja call/filter/tag, shell or
  PowerShell dropper, agent-hijack directive, obfuscated/encoded payload, hidden
  Unicode, active HTML, or external URL/beacon. Non-string template values or
  unsafe path references also fail. Do not render it in a chat UI.
- **`runtime code hooks detected: ... auto_map=...` /
  `trust_remote_code=true`** — a JSON config asks the loader to fetch and run
  Python from the repository. The signature covers the model files, not that
  code. Fail by default; `--allow-check-failures` is for debugging only.
- **`chat-template` warned about a missing template** — advisory: the model may
  still load, but a chat UI will not know the expected message format.
- **`runtime-hooks` warned `too large to inspect` / `unreadable`** — the config
  could not be checked, so the report does not claim it was clean.
- **`content-magic` failed on an executable/archive/script** — the payload
  ships a file that should never be in a model pack. Do not chmod, extract or
  run it.

## Web UI returns 401 or refuses to publish

Writes need a token on every bind, loopback included: the shipped unit binds
`127.0.0.1` behind a public proxy, so a loopback bind is not private.
`planula web` prints the token path on startup:

```
planula web 0.1.0 on http://0.0.0.0:7339
  write token: /home/you/.planula/web.token (0600)
```

```bash
curl -X POST http://127.0.0.1:7339/api/get \
  -H "Content-Type: application/json" \
  -H "X-Planula-Token: $(cat ~/.planula/web.token)" \
  -d '{"modelId":"acme/qwen3-1.7b-gguf","runner":"none"}'
```

Paste the same token into **this node → token** in the UI; it is kept in
`localStorage` and reused. The token is created on first use and stored on
disk, so a restart does not invalidate the browser, and the startup line prints
the path (the value only on a terminal). Catalog reads stay public. If you
really want anonymous writes on a throwaway local instance, start the node with
`--no-token`; it warns, and it is not a thing to expose through a proxy.

A `401` on loopback usually means you set `PLANULA_TOKEN` in the environment
once and forgot; check `echo $PLANULA_TOKEN`.

## Port already in use

`doctor` checks `7337`, `7338`, and `7339`. Common causes:

- a previous `planula web` still running;
- a daemon on `7337` and a web node trying to start its own;
- another service on `7339` — or one on `8080`, which is why
  the default moved.

```bash
lsof -nP -iTCP:7339 -sTCP:LISTEN
```

Run `web` and `daemon` one at a time; both want the peer port. Give a second
seeder a different `--port`.

**Running next to a torrent client.** qBittorrent's Web UI defaults to `8080`
and its torrent port to `6881`; that is why Planula's UI is on `7339`. If
qBittorrent holds `6881`, libtorrent does not fail — it takes the next free
port, and both `planula daemon` and `planula web` print the one they actually
bound:

```
  peers:        6882 (6881 was busy — another client may hold it)
```

That number is what a peer passes to `get --peer`, so use it rather than
assuming `6881`. Planula and qBittorrent can run together; they simply cannot
share the same peer port. `--listen 0.0.0.0:6891` pins it if you would rather
be explicit.

## HF cache landing warns about a different filesystem

Hardlink landing needs `PLANULA_HOME` and the HF cache on the same filesystem.
Otherwise Planula copies, which doubles disk use. Move one, or accept the copy.

```bash
PLANULA_HOME=/data/planula HF_HOME=/data/hf planula get ...
```

Hardlinks also fail on exFAT/FAT32, SMB/NFS/FUSE mounts, cloud-sync folders
(Dropbox, OneDrive, iCloud Drive), WSL2's `/mnt/c`, and Docker bind mounts from a
macOS or Windows host. Named Docker volumes and native Linux filesystems work.
On Windows, NTFS hardlinks need no admin rights — only symlinks do.

## Ollama import leaves a blob the daemon cannot see

Ollama's store is `$OLLAMA_MODELS` if set, else
`/usr/share/ollama/.ollama/models` on a packaged Linux install, else
`~/.ollama/models`. Planula picks a writable system store first, then the user
store. If you run Ollama as a service and Planula as your own user, point both at
the same place:

```bash
export OLLAMA_MODELS=/srv/ollama/models
planula get org/model --runner ollama
```

Or run the CLI as the user that owns the store.

## Disk full during a download

`doctor` warns below 5 GB. A model needs its full size plus headroom for partial
pieces and, if the cache is on another filesystem, a second copy.

Delete stale downloads under `$PLANULA_HOME/downloads`, or point `--dest` at a
larger volume. Do not delete the `.torrent` or manifest of a model you are still
seeding.

## `no catalog at ...`

`planula web` and catalog lookups need `index.json`. Create one or point at the
right directory:

```bash
planula catalog init ./catalog
planula catalog add ./acme__mymodel.planula --catalog ./catalog
planula get acme/mymodel --catalog ./catalog
```

`PLANULA_CATALOG` changes the default. The URL form must point at the directory
that serves `index.json`, with a trailing slash if it is a prefix.

## Windows: long paths and firewall prompts

The HF cache path is deep
(`models--org--name/snapshots/<16-hex>/<filename>.gguf`). Enable long paths
(`LongPathsEnabled=1`) or set `HF_HOME` to a short root such as `C:\hf`.
The first `--listen` triggers a Windows Firewall prompt; allow it or peers
cannot reach you. Outbound transfers and DHT still work behind CGNAT, but no
one can connect inbound.

## The daemon is not reachable

```bash
planula status
```

No daemon means `get` runs inline and exits after verification unless you leave
it seeding. Start one with `planula daemon`, or let `planula web` own it. Check
`PLANULA_DAEMON` if you run it on another port. The control API requires the
token in `$PLANULA_HOME/daemon.token` — keep it on loopback anyway.

## Where to get more detail

- `planula --help`, and `planula <command> --help`.
- [CLI reference](cli.md).
- [Trust model](trust-model.md).
- Logs: run the command in the foreground. The daemon and web UI log to their
  own stdout/stderr; under systemd, use `journalctl -u planula-web -f`.
- Bugs: open an issue with `planula doctor --json` and the failing command.
  Security problems go to private reporting, never a public issue.
