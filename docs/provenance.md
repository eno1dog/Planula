# Model identity

This page is the long version of one sentence in the
[trust model](trust-model.md): a hash is an equality operator, not a statement
about what a file is. It covers the failures that a signature cannot see, why
the obvious fixes do not work, what Planula does instead, and what each of those
things costs you in assumptions.

Everything described here is implemented. Nothing here proves that a model is
the model its name promises, and the last section says why that is not a
limitation of this project but of the problem.

## The need

A signed manifest proves one thing: these bytes were released by the holder of
this key. Two failures survive that, and they are the ones that hurt.

**Substitution.** The signature is valid, by the right key, and the weights are
not what the model's name promises. A re-quantisation sold as the original, a
fine-tune relabelled as its base, a checkpoint from an earlier run, a model
trained on different data and uploaded under a better-known name. Every check
that compares a hash to a hash passes, because the publisher signed whatever
they uploaded, and they are allowed to.

**Impersonation.** The key is not the one that name belongs to. A catalog can
serve its own key under an org name it does not own, and a first-time downloader
has nothing to compare it against. This one is old and well understood, but it
is the reason "just use signatures" has never been enough on its own.

Two more cases are variations rather than categories:

- **A namespace changes hands.** A model id is a name, and names outlive the
  people who registered them. When a repo or an org is deleted and the name is
  taken by someone else, every script and every citation that names it now
  points at different weights. Nothing in the old download breaks, because
  nothing in it was ever bound to a *revision* of a named repository.
- **A branch moves.** `main` is a pointer. "I downloaded `org/model`" is not a
  statement about bytes; it is a statement about a name at a moment.

Published audits of public model hubs keep finding these. One study of
Hugging Face counted 1,574 typosquatting model names, and 10.4% of the models
behind them did something harmful when run. The common thread is that none of
the affected downloads failed a checksum.

## Why the obvious answers do not work

Three families of fix get proposed. All three fail for reasons that are
measurable, not philosophical.

**Weight statistics.** Compute something over the tensors and compare. This was
measured on two fine-tunes of the same base: weight cosine similarity 0.998. The
same model at int4 scores 0.9945. The substitute is *closer to* the original
than the legitimate quantisation is, so no threshold on weight statistics
separates a swap from a re-quantisation. Any scorer tuned to catch one flags the
other.

**Behavioural fingerprints and watermarks.** Ask the model questions, or embed a
signal during training and look for it. Fine-tunes of one base share almost all
of their behaviour, so behaviour separates families, not releases. Watermark
schemes that survive quantisation report detection margins around 0.01, which is
inside the noise of ordinary sampling; the null model that the large-scale
activation-watermark work relies on does not hold out of distribution, so the
false-positive rate is unknown exactly where it matters.

**Attestation.** Sign the build, log the upload. This works for a build artefact
whose builder you trust, and it is the wrong shape for weights: there is no
reproducible build of a training run, so the thing you would attest does not
exist. A transparency log entry says a file was uploaded by an identity; it does
not say what the file contains. Content credentials on a weight file are the
same claim as a publisher signature, one layer further out.

The pattern is the same in all three: they try to make the *weights* carry an
identity. Weights are high-dimensional, cheap to perturb along directions that
preserve behaviour, and expensive to compare. Identity is not a property of
weights. It is a property of a name, a digest and a history, and a digest is
only the middle one.

## What Planula does instead

Five mechanisms, each addressing a specific failure, each with a named
assumption. None of them is a proof; all of them are cheap enough to run during
a code review.

### 1. A pack can be reproduced

```bash
SOURCE_DATE_EPOCH=1765000000 planula pack ./my-model --name acme/my-model --license Apache-2.0
```

The clock used to be read inside the signed body, so two people packing the same
directory produced different `manifest.json` files and different signatures. With
`SOURCE_DATE_EPOCH` set, all four artefacts — `.torrent`, `SHA256SUMS`,
`manifest.json` and `verification.json` — are byte-identical on both machines,
signature included.

That converts "we independently verified it" from a claim into something you can
check, and it is the cheapest corroboration signal there is, because agreement
between independent packers needs no trust in any single one of them. It matters
most exactly when the signature is the thing in doubt.

*Assumption:* the other packer really did pack it independently. *Cost:* one
environment variable.

### 2. A manifest has a 256-bit identity

`revision` is `sha256(SHA256SUMS)[0:16]` — 64 bits, because it is also the
Hugging Face cache directory name. That is right for a slot and wrong for an
identity. A publisher can grind two different releases that share a 64-bit
revision for about 2^32 hashes, which is affordable on a laptop. Endorsements
therefore sign `manifestDigest` as well as `revision`, so one vouch cannot move
to the other release.

`manifestDigest` is the SHA-256 of the canonical signed body: 256 bits, covering
every field the signature covers. `sign_manifest` recomputes it, so a caller who
edits a field and re-signs cannot ship a body that contradicts its own digest,
and `verify` recomputes it again, so a manifest whose digest does not match its
body is refused even when the signature over that body is valid. Endorsements
also bind `identityDigest`, the canonical digest of the structure and
vocabulary cards read from the signed `.gguf`/`.safetensors` files, so a vouch
names the payload the endorser actually inspected.

*Assumption:* SHA-256. *Cost:* zero, it is computed anyway.

### 3. A pack names its upstream revision

When the payload sits inside a Hugging Face cache snapshot, `pack` records
`upstream: {repoId, commit, path}` in the signed manifest; `--upstream
org/name@<commit>` does the same for payloads from anywhere else. A branch moves
and a commit does not, so this is the field that answers "which revision of which
repository", and no digest can answer it.

It is validated on the way in and out: the repo id must look like one, the commit
must be 40 lowercase hex, and the relative path goes through the same traversal
check as every other path.

`get --runner hf` lands files under that same repo-relative path in the cache
snapshot (including the matching `upstream.path`), so `hf://org/model@rev`
verification maps the snapshot back to the signed file list.

`verify` does not take that claim on faith. It asks Hugging Face for the
commit's file metadata and compares every signed file: LFS entries carry a
SHA-256 and size, which are checked directly; non-LFS files are git objects, so
their blob id is checked against the local file when the payload is on disk.
Without the payload those files can only be compared by size, and the check says
`warn` rather than pretending a size match was a hash match. An upstream that
cannot be reached is a `skip`, never a pass; a file missing from the commit, or
one whose hash or size differs, is a `fail`.

*Assumption:* the repository's history is what it claims, Hugging Face serves
that commit honestly, and the commit is immutable. *Cost:* automatic when the
payload came from a cache; one metadata request to `huggingface.co` on the
fixed API endpoint (through the same SSRF filter as every other fetch). When
there is nothing to bind to — a local directory — the field is absent, not
empty, because a provenance claim nobody made is worse than no claim.

### 4. The container can be read

```bash
planula identity ./my-model --compare ./the-copy-i-downloaded
```

This reads the file rather than a hash of it: every tensor's name, shape and
quantisation type plus the declared architecture, and the tokenizer's vocabulary
ids and merge ranks. Both are canonicalised and digested, and `--compare` reports
`same`, `different` or `unknown` for each.

One 271M-parameter GGUF measured while writing this: the structural digest
covers 413 tensor declarations in 12,939 characters of canonical text, and the
tokenizer digest covers a 256k-entry vocabulary. About half a second,
memory-mapped, no model run, no GPU, no reference database.

The verdicts are deliberately asymmetric:

- **`different` is a fact.** These are not the same release, whatever the file
  names say. A payload with the right shapes and someone else's tokenizer is a
  substitution no signature would have caught, because a substituted model signs
  perfectly.
- **`same` is not proof.** A re-quantisation produces the same shapes, and so
  does a different fine-tune of the same base. 413 numbers describe 271 million
  parameters; a fine-tune changes none of them.
- **`unknown` is not a pass.** A GGUF and a `tokenizer.json` encode one
  vocabulary two ways, so their digests are tagged with the spelling and are not
  compared against each other. Reporting that as `different` would be a false
  fact, which is worse than declining.

A `different` tokenizer verdict is a fact about the tokenizer, not necessarily
about the weights: a legitimate re-tokenisation lands there too. Treat it as
"these are not the same release", then look at which side you expected.

*Assumption:* the container's description of itself is accurate — which it has to
be for the model to load. *Cost:* half a second per 300 MB, and it catches a
class of substitution that hashing cannot see at all.

### 5. First contact gets a number a person can say out loud

```bash
planula keys fingerprint            # your own key
planula keys fingerprint --org acme # the key you pinned for that org
planula keys fingerprint --all      # every pin, with its age
```

TOFU has one hole that no design removes: the first key you see is the key you
pin, and the catalog that served it chose it. What a design can do is make the
decision checkable afterwards, by a human, over a channel the key did not arrive
on. Six groups of four digits — about 80 bits of the public key — is a shape
someone will actually read down a phone line, where a hex digest is a shape
people skip.

Pins record the catalog that chose the key (`pinnedFrom`) and when
(`pinnedAt`), so the decision is auditable; `--all` shows pin ages because a
two-year-old pin is a decision nobody re-made. Key changes are a hard failure,
and revocations are remembered locally so a catalog that changes hands cannot
answer `{"revoked": []}` to un-revoke a key you already know was revoked.

*Assumption:* the second channel is not the one the key arrived on. *Cost:* one
phone call per publisher you care about.

## Which mechanism stops which failure

| Failure | Mechanism | What a match buys you | What it assumes |
|---|---|---|---|
| Mirror serves different bytes | per-file SHA-256 and BEP 52 Merkle roots (existing checks) | bit-exactness | SHA-256 |
| Catalog pairs your manifest with someone else's torrent | `torrent-match` (btih against the signed magnet) | same swarm as the signed release | libtorrent agrees with the signed hash |
| Old release passed off as a new one | `manifestDigest` | 256-bit identity of the signed body | SHA-256 |
| Mirror replays an older signed release (rollback) | signed `version` + per-model high-water mark in the pin store | this machine has already seen a higher release from that key | the pin store survives; first contact can be old |
| Publisher stops publishing / mirror replays forever (freeze) | signed `expires` timestamp | the release has a bounded freshness window | the publisher actually republishes |
| Endorsement replayed onto another release with the same 64-bit revision | endorsement's `manifestDigest` + `identityDigest` | vouch names the signed body and the structure/vocabulary read | SHA-256 |
| A name that now points somewhere else | `upstream` repoId + commit, checked by `upstream-match` against Hugging Face | the signed files are the files at that commit | Hugging Face serves that commit honestly |
| Publisher claims an upstream commit and ships different weights | `upstream-match` | a fact that the files and the commit disagree | you have an upstream to check against |
| Publisher signs a substituted model | `identity --compare` against an independent copy | a *fact* that the two differ | you have a second copy |
| "Trust us, we checked" | reproducible pack | you can check it yourself | the other packer acted alone |
| First contact with a key | safety number, pin record, revocation memory | the key is the one the person has | the second channel is clean |

## What is still unsolved

- **A substitute with no second copy.** If a publisher signs different weights
  and you have only their copy, structure and vocabulary tell you only that it is
  the architecture it claims. When the manifest names an upstream revision, the
  `upstream-match` check anchors the files to that commit; when there is no
  upstream, or the upstream is the thing lying, there is no offline check for
  this, for the reasons above. Your options are the publisher's history, a copy
  somebody you trust made, or refusing to rely on the name.
- **Lineage.** "This is a fine-tune of X" is not provable from the artefact. Both
  of them are the same architecture, often the same tokenizer, and their
  behaviour differs by less than the noise in a few hundred sampled prompts.
- **The first key.** You can audit first contact, not authenticate it. A number
  nobody compares is theatre.

These are the limits of the problem, not of the implementation. A system that
claimed to close them would be claiming one of: that weights carry a stable
identity (they do not), that behaviour identifies a release (it identifies a
family), or that a hash says what a file is (it says what a file is *equal to*).

## Try it

```bash
# pack with a fixed clock, so others can reproduce it
SOURCE_DATE_EPOCH=1765000000 planula pack ./my-model --name acme/my-model --license Apache-2.0

# read the container, and compare two copies when you have them
planula identity ./my-model --compare ./downloads/acme__my-model

# the number to read to somebody
planula keys fingerprint --all

# the whole suite, with or without the BitTorrent engine
planula verify ./my-model.planula
python -m planula.verify ./my-model.planula
# or check bytes already on disk / in the HF cache against a published manifest
python -m planula.verify ./downloads/acme__my-model --manifest ./manifest.json
python -m planula.verify hf://acme/my-model@<rev> --manifest ./manifest.json
```
