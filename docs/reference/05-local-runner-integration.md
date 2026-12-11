# Local Runner Integration — the Universal Landing Zone

Verified from official Ollama/LM Studio/huggingface_hub docs — 2026-11-14.

## 1. Ollama

- Models live at `~/.ollama/models/` (`blobs/sha256-<digest>` + `manifests/<registry>/<publisher>/<model>` JSON pointers), Docker-registry-like content-addressed storage. Relocatable via `OLLAMA_MODELS`.
- **Import a local GGUF** (official `docs/import.mdx`):

```dockerfile
FROM /path/to/file.gguf           # single file
FROM /path/to/model-*.gguf        # split GGUF — keep original shard filenames
FROM /path/to/safetensors/dir    # or FROM . in a weights dir
```
```shell
ollama create my-model -f Modelfile
ollama run my-model
```

- Modelfile: `FROM` (required), `PARAMETER` (num_ctx, temperature, …), `TEMPLATE` (Go templates `{{ .System }} {{ .Prompt }}`), `SYSTEM`, `LICENSE`, `MESSAGE`.
- Ollama does **not** quantize on import (quantize first with `llama-quantize`). `ollama show --modelfile <model>` dumps a reconstructable Modelfile.
- **`ollama create` copies the file into its blob store unless the blob is already
  there.** Planula pre-links the GGUF at `blobs/sha256-<digest>` first, so `create`
  finds it and skips the copy (probed on ollama 0.40.15: the hardlink survives and
  `nlink` stays 2). A cross-device landing falls back to a copy.

## 2. LM Studio

- Layout (official docs): `~/.lmstudio/models/publisher/model/model-file.gguf` — "aims to preserve the directory structure of models downloaded from Hugging Face."
- **Import CLI**: `lms import <path/to/model.gguf>` with `--user-repo <user>/<repo>`, `-y`, and crucially **`-c/--copy`, `-L/--hard-link`, `-l/--symbolic-link`** (default is *move*; only one mode may be chosen).
- Does NOT read the HF cache — files must be in `~/.lmstudio/models` (or a configured directory).

## 3. llama.cpp

- Needs only the file: `llama-server -m /path/to/model.gguf` (split GGUFs: point at first shard). Zero-integration baseline; prefer **hardlinks over symlinks** (some tool versions balk at symlinked GGUFs).

## 4. transformers / HF cache

- See doc 02 §6 for the full `models--org--name/{blobs,snapshots,refs}` layout. Materializing blobs-by-hash + symlink snapshot + `refs/main` = fully valid offline cache entry that `from_pretrained("org/name")` loads with zero changes.

## 5. The universal landing zone strategy (the gap nobody fills)

Goal: **one download, four tools, zero duplicate bytes.**

1. **Canonical landing zone**: single verified directory per model, laid out in HF-cache shape (it's the only layout with semantics — content-addressed blobs + revision refs — that a major ecosystem consumes natively and offline).
2. **Ollama**: generate a `Modelfile` (TEMPLATE/PARAMETER from model metadata, `FROM` → GGUF path) next to the snapshot; either run `ollama create` automatically (documenting the disk cost of the copy) or leave it one command away. Prefer hardlink mode where filesystems allow.
3. **LM Studio**: `lms import <gguf> --symbolic-link --user-repo org/name`, or write the `~/.lmstudio/models/<publisher>/<model>/` tree directly with symlinks.
4. **llama.cpp**: snapshot path just works with `-m`.
5. **Seeding stays on by default from the landing zone** — link, never move (the lesson of both `pf seed` and `mt seed`).
6. Expose all four consumer paths from one command.

Coverage today: Pirate Face lands HF-cache only (Python); unmuzzle 2/4 (HF cache + ships a Modelfile); mt writes a plain folder; **nobody touches LM Studio**.

## Sources

- Ollama import: https://github.com/ollama/ollama/blob/main/docs/import.mdx
- Ollama Modelfile: https://github.com/ollama/ollama/blob/main/docs/modelfile.mdx
- Ollama API: https://github.com/ollama/ollama/blob/main/docs/api.md
- LM Studio import (app): https://lmstudio.ai/docs/app/advanced/import-model
- LM Studio import (CLI): https://lmstudio.ai/docs/cli/local-models/import
- HF cache guide: huggingface_hub `docs/source/en/guides/manage-cache.md`
