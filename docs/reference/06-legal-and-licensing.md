# Legal & Licensing Reference

All license terms verified from primary texts; legal framework from statute/case history — 2026-11-14.

## 1. Permissive licenses (the "always safe" tier)

Apache-2.0, MIT, BSD-2/3 all expressly permit commercial use, redistribution, and modification. Distributor obligations:

| License | Must include | MAU clause |
|---|---|---|
| Apache-2.0 | LICENSE copy, state changes, NOTICE file if present; patent grant + retaliation | none |
| MIT | copyright + permission notice | none |
| BSD-2/3 | copyright notice; (3-clause) no endorsement | none |

Torrent packaging implication: each payload carries the upstream `LICENSE`/`NOTICE` files alongside the weights — satisfies notice clauses mechanically. Apache-2.0's patent grant is a real redistributor advantage.

**Current-gen facts:** DeepSeek (MIT/Apache-2.0), Qwen3 (mostly Apache-2.0), Mistral (Apache-2.0), Phi (MIT), **Gemma 4 moved to Apache-2.0**. The ecosystem is converging on permissive.

## 2. Community licenses — verified redistribution terms

| Requirement | Llama Community | Gemma Terms | Qwen LICENSE (Qwen2.5 era) |
|---|---|---|---|
| Include license copy | ✔ §1b(i) | ✔ §3.1(2) | ✔ §3(a) |
| Attribution notice file (fixed text) | ✔ | ✔ | ✔ |
| Pass through use restrictions/AUP | ✔ AUP incorporated | ✔ §3.2 enforceable downstream | ✔ via agreement copy |
| Mark modified files | (derivatives yours) | ✔ prominent | ✔ prominent |
| MAU threshold | >700M MAU → Meta license | **none** | >100M MAU **and commercial** → Alibaba license |
| Governing law | California | California | **China (Hangzhou)** |

Readings for an index/seed operator:
- **The MAU clauses bind giant downstream deployers, not you** — an index has ~0 MAU. They are not a redistribution barrier.
- Qwen: most of the Qwen3 family is Apache-2.0 — the Qwen LICENSE mainly governs Qwen2.5-era models. **Per-model SPDX checking is mandatory, not optional.** China governing law is the awkward clause; prefer the Apache-2.0 tier where available.
- Gemma: Google reserves a theoretical remote-restriction right (untested for offline weights); conditions are mechanical (license copy + notice + restriction pass-through + modified-file marking).

## 3. What NOT to redistribute

| Class | Verdict |
|---|---|
| Gated HF repos (Llama request-gates, click-throughs) | **metadata-only catalog entries, never rehost weights** (LLM Torrents' rule: "No gated-weight rehosting") |
| Research-only / no-redistribution licenses | exclude entirely |
| CC-BY-NC / non-commercial weights | exclude or clearly tag (conflicts with any commercial index operation) |
| OpenRAIL-M | redistributable with conditions — use restrictions propagate downstream in-payload |
| Abliterated/decensored derivatives of Apache-2.0 bases | legal green light exists; policy question |

## 4. Index exposure: DMCA §512 + Grokster

- A magnet/torrent directory is squarely a **§512(d) "information location tool"**; hosting user-submitted .torrent files is §512(c). Compliance checklist: designate + register a DMCA agent with the Copyright Office (renew every 3 years), public takedown page, repeat-infringer policy for submitters, expeditious takedown, counter-notice with 10–14 day restore. This caps worst-case outcomes at injunctive relief rather than statutory damages.
- ***MGM v. Grokster* (2005)**: liability requires **inducement intent** — marketing the service for infringement. A curated lawful-weights index (SPDX gating, license files in payload, open-weights-only policy) structurally lacks it. The real risk is user-submitted infringing content slipping through — that's what the gate + takedown path is for.
- The historical worst cases (TPB convictions, KickassTorrents seizure, isoHunt's $110M) were overwhelmingly-infringing catalogs with adversarial posture — all distinguishable, all cautionary.
- Takedown "removal" for a torrent index = delisting from catalog + revoking manifest signature (you can't un-swarm a torrent, but §512 protects the index, not the swarm). Add a **Revocations** page for publisher-requested delistings that aren't copyright claims (LLM Torrents pattern).
- Live precedent: Pirate Face, LLM Torrents, Model Torrent, Academic Torrents (501(c)(3), 13+ years, "never received an order to turn over user information") all operate openly under this posture.

## 5. Hosting

- **Hetzner: BitTorrent traffic is NOT prohibited** (prohibited list = crypto mining, network scanning, fake source IPs; verified from their service agreement). What gets you terminated is infringing-content complaints, routed via abuse@. Model Torrent openly runs a 24/7 seeder on Hetzner.
- Best practice: **index and seeders on separate infrastructure**; honor abuse mail fast.
- Domain risk: solved architecturally — "identity is a magnet, not a domain" + mirrorable signed catalog (git/HTTPS/IPFS). A registry can seize a domain, not an infohash.
- Structure options with precedent: US 501(c)(3) (Academic Torrents), or GitHub-org foundation + AGPL-code/CC0-catalog (Model Torrent). The AGPL/CC0 split keeps forks possible and prevents enclosure.

## 6. Branding: "QModel" is taken

Verified collisions:

| Collision | What | Risk |
|---|---|---|
| **qmodel.tech** + community.qmodel.tech + github.com/qiantongtech/qModel | Active Chinese enterprise AI model-lifecycle management platform ("qModel 算法模型平台") | **High — same name, same industry, live product + open-source repo** |
| qmodel.app | niche quantum tool | low |
| HF repos named QModel, "qModeL" MRI paper | search noise | low |

Also: "Q" reads as Qwen-derivative in this space. **Rename before anything public** — run a USPTO/EUIPO/CNIPA search on the new name first. Cheap now, expensive later.

## Sources

- Llama Community License: https://ai.meta.com/llama/license/
- Gemma Terms: https://ai.google.dev/gemma/terms · Gemma 4 (Apache-2.0): https://ai.google.dev/gemma/apache_2
- Qwen LICENSE: https://huggingface.co/Qwen/Qwen2.5-72B-Instruct/raw/main/LICENSE
- §512: https://www.copyright.gov/512/
- MGM v. Grokster: https://supreme.justia.com/cases/federal/us/545/913/
- Hetzner service agreement: https://www.hetzner.com/legal/cloud-server/
- LLM Torrents artifact policy: https://www.llmtorrents.com/artifact-policy
- Academic Torrents about: https://academictorrents.com/docs/about.html
- qModel collision: https://qmodel.tech/ · https://github.com/qiantongtech/qModel
