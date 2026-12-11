# Trust, Signed Manifests & Verification Reference

Verified from primary sources (unmuzzle SPEC.md/AGENTS.md, mt PROTOCOL.md, Pirate Face pages, HF docs, RFC 8785) — 2026-11-14.

## 1. Canonical JSON (RFC 8785 / JCS)

- One byte-exact serialization so `sign(json)` means the same thing in every language: keys sorted by UTF-16 code units, no whitespace, ECMAScript number formatting.
- **QModel rule: manifest numeric fields must be integers ≤ 2^53 or strings** (file sizes fit; hashes are hex strings). JCS operates on I-JSON which already imposes this.
- Python: **`rfc8785`** (Trail of Bits, zero-dep, passes RFC test vectors). `jsoncanon` also exists. Note `canonicaljson` is a *different* scheme, not JCS.
- Pragmatic alternative (proven in production by unmuzzle + Pirate Face): don't canonicalize JSON — sign a **line-oriented text manifest** (`<sha256>␣␣<path>` per line, sorted, trailing newline = sha256sum convention). Verifiable by `sha256sum -c` and minisign.

## 2. Signing schemes

| | PyNaCl Ed25519 | minisign | Sigstore |
|---|---|---|---|
| Verifier needs | your code + trust store | ubiquitous CLI (brew/apt) | sigstore client + Fulcio/Rekor online |
| Offline verify | trivial | trivial | partially |
| Key rotation | you design it | you design it | natural (OIDC identity) |
| Fit for censorship-resistant index | ✅ | ✅✅ | wrong trust root |

**Recommendation:** Ed25519 (PyNaCl) as the crypto core, **minisign on-disk key formats** as the human-facing interchange (battle-tested tooling, unmuzzle interop). Sigstore only for signing QModel's own release binaries.

## 3. TOFU key pinning (unmuzzle's design — the best working pattern)

!!! note "Design note, not shipped behaviour"
    Planula implements the first two bullets: a client-side pin store at
    `~/.planula/known_publishers.json`, keyed by publisher org, and a loud
    failure on mismatch unless `--accept-new-key` is passed. It has no baked-in
    official root key, no `index/publishers.json` and no `index/operators.json`;
    `planula.trust`, `planula.trust.OFFICIAL_KEYS` and the operator set below
    describe unmuzzle's scheme, which this note borrowed from.

```
~/.planula/known_publishers.json     # client-side pin store
index/publishers.json               # server-side key continuity (in git index)
planula.trust.OFFICIAL_KEYS          # root key(s) baked into the pip package
index/operators.json                 # root-signed operator set
```

- First `get org/name` pins the publisher pubkey; later mismatch **aborts** (SSH-style).
- Deliberate rotation requires `--accept-new-key`; surprise key change = loud failure.
- Official org key additionally pinned **inside the package** — a channel no index host can touch. Fails closed even on first use.
- Operator set (`operators.json`) is signed by the offline root; canonical payload = sorted keys, compact separators, trailing newline (no JCS needed — constrained payload).
- Index repo enforces continuity: existing orgs can't change keys without review.

## 4. Case studies

### unmuzzle (verified from SPEC.md)

- Index = plain JSON in a git repo (`index/index.json` + one file per model), auto-synced to an R2 mirror; any copy usable via `--index` / env var.
- Entry fields: `name, description, base_model, license, tags, added, files[{path,size,sha256}], mirrors{http[], torrent, magnet}, publisher_pubkey, signature`.
- **Signed payload = sha256sum-style text manifest**, minisign-signed. `revision = sha256(canonical_manifest)[0:16]` → HF cache slot.
- Prefers `.torrent` file over bare magnet (a magnet needs one reachable peer to get metadata; `.torrent` + webseed downloads at zero peers).
- CI: PRs auto-merge only if only `index/models/*.json` touched, signature verifies, mirrors answer range probes with exact sizes, key continuity holds. Standing `verify_release.py` probes everything every 6h.

### Model Torrent (verified from PROTOCOL.md, frozen v1)

- Identity = BTv2 infohash/magnet, never a domain. **Quant rule: hash the file, not the folder** — identical GGUF bytes must share one swarm.
- Manifest JSON: `schemaVersion, modelId, files[{path,size,sha256}], license{spdx, redistributable}, publisher{keyId, signature}, magnet, webseeds, createdAt`. Signature = base64 ed25519 over canonical bytes with empty signature field. Keyrings deferred.
- **License gate is protocol-level:** ingest MUST reject off-allowlist SPDX. Allowlist: Apache-2.0, MIT, BSD-2/3, CC-BY-4.0, CC-BY-SA-4.0, CC0-1.0, OpenRAIL-permissive. Llama/Gemma excluded in v1 pending review.
- Webseeds are accelerators, never trust root; untrusted mirrors safe because per-file sha256 detects tampering.

### Pirate Face

- Trust root = **Hugging Face itself**: files checked against HF fingerprints (sha256 for LFS, git-sha1 otherwise) at pinned revisions. No publisher signatures; identity is social (verified HF account linkage).
- Submission requires base64 `.torrent` (≤3 MB, magnet-only rejected), per-file SHA-256 manifest, evidence, six acknowledgment booleans. Site strips user trackers/webseeds and rewrites its own.
- Weakness (their own admission path): if HF delists AND zero seeds, trust degrades to swarm history. Provenance log is their mitigation.

### Modelswarm (design-stage, worth stealing from)

- Piece-level verification **during** download via v2 pieces roots inside the signed release (vs end-of-file sha256 only).
- "Integrity is not safety": safetensors/GGUF normal; pickle-family flagged, requires confirmation; scanners as replaceable signed services.

## 5. Model file format security

- **Pickle (`.bin .pt .ckpt .pth .pkl`) = arbitrary code execution on load.** HF runs `picklescan` (static `pickletools` walk, no execution) — but a clean scan is NOT proof of safety.
- **safetensors**: length-prefixed JSON header + raw bytes; no execution primitive. **GGUF**: typed metadata table + tensor bytes; no execution primitive.
- QModel UX: classify at publish time (`safe` / `exec-risk` / `unknown`), store classification **in the signed manifest**, CLI requires `--allow-pickle` for exec-risk, web UI warns inline before download. Verify hash before any loader runs. Signatures prove origin, not intent.

## 6. HF cache layout (verified, huggingface_hub v2.4.0)

```
~/.cache/huggingface/hub/
  models--<org>--<name>/
    blobs/<sha256 or git-sha1>          # actual bytes; LFS blobs named by sha256
    snapshots/<commit>/                 # relative symlinks ../../blobs/<sha>
    refs/main                           # text file: current commit hash
    trees/<commit>.json                 # cached file listing (optional)
```

- LFS blob names = file sha256 → **a verified torrent download can hardlink into `blobs/` with zero re-hashing**.
- transformers resolves `org/name` → refs/main → snapshots/<commit>; offline works with `HF_HUB_OFFLINE=1`.
- Use `revision = sha256(manifest)[0:16]` as the snapshot dir name (unmuzzle's trick) — any stable content-derived string works offline.

```python
def install_into_hf_cache(repo_id, files, cache_dir, revision):
    # files: {relative_path: local_verified_path}
    root = os.path.join(cache_dir, f"models--{repo_id.replace('/', '--')}")
    os.makedirs(f"{root}/blobs", exist_ok=True)
    snap = f"{root}/snapshots/{revision}"
    os.makedirs(snap, exist_ok=True)
    for rel, src in files.items():
        blob = f"{root}/blobs/{sha256_file(src)}"
        if not os.path.exists(blob):
            os.link(src, blob)  # hardlink saves 40GB
        link = os.path.join(snap, rel)
        os.makedirs(os.path.dirname(link) or snap, exist_ok=True)
        if os.path.lexists(link):
            os.remove(link)
        os.symlink(os.path.relpath(blob, snap), link)
    open(f"{root}/refs/main", "w").write(revision)
```

## 7. QModel manifest schema (design synthesis)

```json
{
  "schemaVersion": 1,
  "modelId": "qwen/qwen3-8b-gguf",
  "revision": "1f3a9c0d2e4b5a67",
  "description": "Qwen3-8B GGUF quantization set",
  "baseModel": "Qwen/Qwen3-8B",
  "upstream": {
    "source": "huggingface",
    "repoId": "Qwen/Qwen3-8B-GGUF",
    "revision": "eb9eb208...",
    "fileSha256": { "Qwen3-8B-Q4_K_M.gguf": "<hex>" }
  },
  "license": { "spdx": "Apache-2.0", "redistributable": true },
  "files": [
    { "path": "Qwen3-8B-Q4_K_M.gguf", "size": 5027783488,
      "sha256": "<hex>", "format": "gguf", "execRisk": false }
  ],
  "magnet": "magnet:?xt=urn:btih:...&xt=urn:btmh:1220...&dn=...&tr=...&ws=...",
  "torrentUrl": "https://mirror.example/qwen3-8b.torrent",
  "webseeds": ["https://mirror.example/qwen3-8b/"],
  "publisher": {
    "org": "qwen",
    "keyId": "ed25519:sha256:<fingerprint>",
    "pubkey": "<base64>",
    "signature": "<base64 sig over JCS-canonical manifest minus signature fields>"
  },
  "signature": "",
  "createdAt": "2026-11-14T00:00:00Z"
}
```

Design decisions:
1. **Sign two payloads** (defense in depth): (a) JCS-canonical manifest JSON with `signature: ""`; (b) the sha256sum text manifest — tool-verifiable everywhere.
2. **Signature covers the magnet** → swapped trackers/webseeds break the signature (stricter than Pirate Face, matches mt). Tension: can't add trackers post-signing. Resolution: sign a minimal magnet (xt + dn + own tracker); clients append extra trackers/DHT locally. Document the choice.
3. `revision` = first 16 hex of sha256(file-list text manifest) → HF cache slot; same weights = same slot everywhere.
4. Key lifecycle per §3 (TOFU + package-pinned root + operators.json).
5. License gate at ingest: protocol-level SPDX allowlist + `redistributable` flag (mt's rule).

**Where the shipped schema differs** (this section is the design synthesis, not
the format; the format is [trust-model.md](../trust-model.md)): signatures live
in a top-level `signatures: {manifest, sums}` object rather than inside
`publisher`; `manifestDigest` carries the 256-bit SHA-256 of the canonical signed
body, because `revision` is a 64-bit cache directory name; `upstream` is
`{repoId, commit, path}` with a 40-hex git commit (a branch moves, so it would be
the wrong thing to pin); `torrentUrl` is optional.

## Sources

- unmuzzle SPEC.md: https://raw.githubusercontent.com/zengjiajun0623/unmuzzle-hub/main/SPEC.md
- unmuzzle AGENTS.md: https://raw.githubusercontent.com/zengjiajun0623/unmuzzle-hub/main/AGENTS.md
- mt PROTOCOL.md: https://raw.githubusercontent.com/modeltorrent-foundation/mt/main/PROTOCOL.md
- Pirate Face seeding guide: https://pirateface.co/articles/practical-guide-to-seeding-ai-models
- RFC 8785 + PyPI rfc8785: https://pypi.org/project/rfc8785
- HF pickle security: https://huggingface.co/docs/hub/en/security-pickle
- HF cache layout: https://huggingface.co/docs/huggingface_hub/en/package_reference/file_download
- minisign: https://jedisct1.github.io/minisign/
- Modelswarm: https://bitsocial.net/projects/modelswarm
