# Security Policy

Planula moves bytes between untrusted peers and then asks you to load them into
a model runtime. That makes the trust boundary explicit: **a valid signature
proves who published a release, not that the release is safe to execute.** This
document covers what we consider a vulnerability, how to report one, and what we
promise in return.

## Supported versions

| Version | Supported | Notes |
|---|---|---|
| `0.1.x` | ✅ | Current development line; security fixes land here |
| `< 0.1` | ❌ | Pre-release snapshots, not distributed |

We are pre-1.0. Fixes ship as patch releases on the current minor line; there is
no long-term-support branch yet. Once `1.0` is tagged this table will list the
last two minor lines.

## Reporting a vulnerability

**Please do not open a public issue for a security problem.**

Use either channel:

1. **GitHub private vulnerability reporting** (preferred) —
   <https://github.com/eno1dog/Planula/security/advisories/new>
2. **Email** — `security@planula.dev`, once the domain is live. There is no
   publishing key yet, so the address is for reports you are comfortable
   sending in cleartext; if yours is not, use channel 1. When a key exists its
   fingerprint goes in <https://planula.dev/.well-known/security.txt>.

A useful report includes: affected version (`planula --version`), platform and
Python version, the command or code path involved, a minimal reproduction, and
the impact you believe it has. Proof-of-concept files are welcome; please do not
attach multi-gigabyte model payloads — a small synthetic file that reproduces
the parser or verification behaviour is enough.

### What to expect

| Stage | Target |
|---|---|
| Acknowledgement of report | 3 business days |
| Initial triage + severity assessment | 10 business days |
| Fix or documented mitigation for Critical/High | 30 days |
| Fix or documented mitigation for Medium/Low | 90 days |
| Public advisory | Coordinated with reporter, normally at fix release |

We follow a **90-day disclosure deadline**. If we have not shipped a fix or an
agreed mitigation in that window, you are free to publish. We will credit you in
the advisory unless you ask us not to.

### Safe harbour

We will not pursue legal action against researchers who: act in good faith,
test only against their own installations or the project's own infrastructure,
avoid privacy violations and data destruction, and give us reasonable time to
respond before public disclosure. If a third party brings action against you for
such research, we will make clear that your conduct was authorised under this
policy.

## Scope

In scope — anything that breaks one of the guarantees Planula advertises:

| Area | Example issues we want to hear about |
|---|---|
| **Manifest trust root** | Signature bypass, canonicalisation (JCS) mismatch between signing and verification, replaying a signature onto different files or a different revision, TOFU pin bypass, key-id collision |
| **Payload integrity** | A file that verifies against a manifest but differs from what the publisher signed, hash comparison that fails open, a `skip` result silently treated as a pass |
| **Path handling** | `../` traversal, absolute paths, symlink escape or smuggling when landing into the HF cache, Ollama blob store, or a user-supplied `--dest`; overwriting files outside the download root |
| **Archive/format parsing** | Hostile GGUF or safetensors headers (out-of-bounds offsets, overlapping regions, absurd tensor counts) that crash, hang, or cause out-of-bounds reads; pickle detection bypass via extension or magic-byte spoofing |
| **SSRF / network** | Reaching loopback, link-local, or cloud-metadata endpoints through a webseed, tracker, or catalog URL; `file://` or redirect tricks |
| **Daemon / web control plane** | Auth bypass on `--token` POST endpoints, CSRF on state-changing routes, DNS-rebinding against the loopback control API, command injection through torrent or model metadata |
| **Local privilege** | Key file permissions, symlink attacks on `~/.planula`, unsafe temp files, TOCTOU during landing |
| **Supply chain** | Anything that lets a compromised dependency or release artifact become trusted without a signature check |

Out of scope:

- **A signed-but-malicious model.** Signatures authenticate publishers, they do
  not sandbox weights. Pickle-format files are flagged and refused by default,
  and `--allow-pickle` is an explicit user decision. Report the *publisher* to
  the catalog operator, not as a code vulnerability.
- **Denial of service by a peer sending junk.** libtorrent discards bad blocks;
  bandwidth exhaustion by a hostile swarm is expected P2P behaviour.
- **Legal status of any particular model license.** See `docs/reference/06-legal-and-licensing.md`.
- Findings that require an already-compromised machine, a malicious `$PATH`
  entry the user created, or physical access.
- Missing hardening headers or version banners on a *self-hosted* `planula web`
  instance that the operator exposes to the internet without `--token` and TLS.

## Hardening checklist for operators

If you run `planula web` or `planula daemon` beyond localhost:

- Put TLS in front (Caddy example: `packaging/Caddyfile`). `planula web`
  requires a write token by default; set `--token` to choose its value, and
  never pass `--no-token` on a reachable host.
- Bind the daemon control API to `127.0.0.1` and leave `--no-token` off: the
  daemon requires `$PLANULA_HOME/daemon.token`, generated on first use.
- Keep `--allow-private-webseeds` off outside tests — it disables SSRF
  protection for loopback/private ranges.
- Run as an unprivileged user; `~/.planula/keys/publisher.json` is chmod `600`
  and must stay that way.
- Treat the catalog you serve as public data: it is signed and mirrorable, so
  never put secrets in it.

## Cryptographic design (for reviewers)

- Ed25519 (PyNaCl) signatures over two payloads: JCS-canonical manifest JSON
  (RFC 8785) with signature fields removed, and a sorted `sha256sum`-style text
  file.
- `revision = sha256(sums_text)[0:16]`, doubling as the HF-cache snapshot id.
- Publisher keys pin on first use (TOFU) in
  `~/.planula/known_publishers.json`; a mismatch aborts unless the user passes
  `--accept-new-key`.
- Catalog revocation lists (`revoked.json`) are checked before any bytes move.
- BitTorrent v2 per-file SHA-256 Merkle trees verify every 16 KiB block on
  arrival; manifest hashes are re-checked per file after transfer.
- Endorsements are signatures over `{modelId, revision, checksDigest}` by keys
  other than the publisher's, so they cannot be replayed across releases.

Known, accepted limitations are tracked in [`docs/security.md`](docs/security.md)
and the [trust model](docs/trust-model.md).
