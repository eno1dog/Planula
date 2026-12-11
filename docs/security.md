# Security policy

Planula moves bytes between untrusted peers and then asks you to load them into
a model runtime. The trust boundary is explicit: **a valid signature proves who
published a release, not that the release is safe to execute.**

## Supported versions

Planula is pre-1.0. Security fixes land on the current minor line; there are no
backports.

| Version | Supported |
|---|---|
| `0.1.x` | Yes |
| `< 0.1` | No |

## Reporting

Do not open a public issue for a security problem. Use either channel:

1. **GitHub private vulnerability reporting** —
   <https://github.com/eno1dog/Planula/security/advisories/new>
2. **Email** — `security@planula.dev`

Include the version (`planula --version`), platform, the command or code path,
a minimal reproduction, and the impact you believe it has. A small synthetic
payload that reproduces a parser or verification bug is more useful than a
multi-gigabyte model.

We aim to acknowledge within 3 business days, give an initial assessment within
10, and agree a fix or mitigation within 30. Coordinated disclosure defaults to
90 days from acknowledgement, shortened if the issue is already public or
actively exploited.

## In scope

Anything that breaks "the bytes you seed are the bytes that were signed", or
that lets a remote party influence your machine without consent:

- signature forgery, signature stripping, key substitution, accepting a revoked
  key, or canonicalisation confusion between JCS and the verifier;
- accepting a BEP 52 `pieces root` whose piece layers do not match;
- path traversal, absolute paths, NUL bytes, symlink escape, archive slip, or
  writing outside the download root;
- parser denial-of-service on untrusted input (bencode, JSON, torrent metadata,
  GGUF and safetensors headers), or any code-executing deserialisation
  (`pickle`, `marshal`, `eval`, `exec`, unsafe YAML) on untrusted data;
- SSRF through catalog URLs, webseeds, trackers, mirrors, or redirects,
  including DNS rebinding past the filter;
- TLS verification bypass, or trusting a tracker-supplied URL over the manifest;
- a catalog entry that misrepresents the upstream weights;
- compromise of the release pipeline or a published artifact that does not
  match its attestation.

## Out of scope

- The absence of anonymity. Swarms are public by design.
- Content moderation of catalog entries. Report the publisher to whoever operates
  the catalog you are using; a signed-but-mislabelled entry is a metadata bug, not
  a Planula vulnerability.
- Vulnerabilities in third-party dependencies with no Planula-specific
  exploitation path. Report them upstream, and tell us if our usage makes it
  worse.
- Malicious model weights that are correctly signed and honestly described.
- Anything requiring physical access or a compromised device.
- Automated scanner output with no demonstrated impact.

## Safe harbour

We will not pursue legal action or report you to a platform for research that
stays in scope, uses your own accounts and infrastructure, avoids privacy
violations and service degradation, gives us reasonable time to fix before
disclosure, and does not exfiltrate more data than needed to demonstrate the
issue. If in doubt, ask first.

The full policy, including the disclosure timetable and what a useful report
contains, is in
[SECURITY.md](https://github.com/eno1dog/Planula/blob/main/SECURITY.md).
