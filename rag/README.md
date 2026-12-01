# BLACK LAPTOP â€” Local English-Only RAG

This folder provides a local **Retrieval-Augmented Generation
(RAG)** knowledge base. Everything runs on this machine. Nothing is uploaded to
any third-party service. Everything is in English, and **non-English documents
are automatically detected and skipped**.

## What it does

`rag_tool.py` scans the folder for document-like text files, keeps only English
content, splits documents into overlapping chunks, embeds each chunk with a
local embedding model, and saves a searchable index. Queries embed your question
and return the most relevant chunks with their source file, title, heading, and
a similarity score.

### Ingested files

Included extensions: `.md`, `.markdown`, `.mdx`, `.txt`, `.text`, `.rst`,
`.adoc`, `.org`. Source markdown such as OSRS-Wiki, MARKDOWNS, TUTORIAL ISLAND,
and RIP WIKI is picked up.

### Excluded

- Version-control internals (`.git`), caches (`__pycache__`, `node_modules`, ...)
- Scratch / infrastructure folders: `log`, `logs`, `tool-output`, `shell`, `repos`
- This tool's own output folder `rag/`
- Binaries and data stores: `*.db`, `opencode.db*`, `*.sqlite`, `*.pyc`, images
- `requirements.txt` and similar package lists
- Code files (`.py`, `.js`, ...); only prose documents are indexed
- Any document detected as not English

## Requirements

- Python 3.10+ (tested on 3.11)
- `numpy`
- One embedding backend (both run entirely on this machine):
  - **torch + transformers** (default, fast; uses your GPU if available).
    Embedding model **BAAI/bge-small-en-v1.5** (English, 384-dim). Fetched once
    into the local Hugging Face cache on first build; no network is needed
    afterward. **No document content is ever sent anywhere.** Override the model
    with `RAG_TORCH_MODEL`. Force a backend with `RAG_BACKEND=torch` / `llama`.
  - **llama-cpp-python** (fallback). Uses a local GGUF embedding model; default
    **nomic-embed-text-v1.5.Q4_K_M.gguf** (English, 768-dim), auto-discovered
    under `~/.lmstudio`, overridable with `RAG_EMBED_MODEL`
    (or `RAG_EMBED_MODEL_PATH`).

Only model weights are downloaded (once) for the torch backend; your documents
never leave your machine, and retrieval itself runs fully offline.

## Usage

Run from this `rag/` folder. The corpus root defaults to the parent folder
(the configured corpus); the index is written to `rag/index/`.

```powershell
# Build (or rebuild) the index
python rag_tool.py build

# Ask a question; returns top-k chunks with sources
python rag_tool.py query "What is Tutorial Island?" -k 5

# Machine-readable output
python rag_tool.py query "How do I train combat?" --json

# Show index metadata
python rag_tool.py stats
```

### Build options

```text
--root PATH        Folder to ingest (default: parent of rag/)
--out PATH         Index output dir (default: <root>/rag/index)
--max-chars N      Max characters per chunk (default: 1800)
--overlap N        Overlap between chunks in characters (default: 150)
--exts LIST        Comma-separated included extensions
--limit N          Process only the first N files (testing)
```

### Query options

```text
-k / --top-k N     Number of results (default: 5)
--min-score F      Drop results below this cosine score (default: 0.0)
--json             Emit JSON
--snippet N        Snippet length in text output (default: 400)
```

## How it works

1. **Scan** the corpus, pruning excluded directories and non-document files.
2. **English-only filter.** A dependency-free heuristic inspects each document
   (and each chunk): it strips code, URLs and markup, rejects non-Latin scripts
   and heavy non-ASCII content, and requires common English function words in
   longer texts. Short snippets are kept only if pure ASCII. Rejected documents
   are listed in `rag/index/build_report.json`. It is a heuristic; a small
   number of edge cases may slip through, and English documents containing a few
   foreign proper nouns are kept.
3. **Chunk.** Markdown is split on headings (heading path is recorded; fenced
   code is not mistaken for headings), then into overlapping ~1800-character
   windows with soft breaks on paragraph/sentence boundaries. Title + heading
   are prepended to the embedded text for retrieval context; raw text is stored.
4. **Embed.** Chunks are embedded in batches and L2-normalized. Default
   backend: BGE-small-en-v1.5 via torch + transformers (CUDA if available;
   CLS pooling; queries use the BGE query prefix
   "Represent this sentence for searching relevant passages:"). Fallback:
   nomic-embed-text-v1.5 via llama-cpp-python (`search_document:` /
   `search_query:` prefixes).
5. **Retrieve.** Cosine similarity (dot product of normalized vectors); top-k.

## Outputs (in `rag/index/`)

- `chunks.jsonl` â€” one JSON object per chunk: `id`, `source`, `title`,
  `heading`, `chunk_index`, `text`
- `vectors.npy` â€” float32 `(num_chunks, dim)` L2-normalized embeddings
- `meta.json` â€” backend, model, dim, counts, prefixes, creation time
- `build_report.json` â€” full build stats, skipped files, timing

## Rebuilding

Re-run `python rag_tool.py build`. It rewrites `chunks.jsonl`, `vectors.npy`,
`meta.json`, and `build_report.json`. New or edited documents are picked up on
the next build; this `rag/` folder is excluded from ingestion.

