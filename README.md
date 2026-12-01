# Offline OSRS Wiki RAG

A fully local Retrieval-Augmented Generation (RAG) search tool for an offline copy of the Old School RuneScape Wiki.

## Contents

- `rag/rag_tool.py` — build, query, and inspect the local index
- `rag/index/` — prebuilt OSRS Wiki index and embeddings
- `rag/README.md` — implementation details and advanced options

The uploaded index contains 4,113 OSRS Wiki documents and 24,746 searchable chunks. The full source wiki dump is not included.

## Requirements

- Python 3.10+
- `numpy`
- `torch` and `transformers`
- A local copy of the BAAI/bge-small-en-v1.5 embedding model, downloaded once through the Hugging Face cache

Install the Python dependencies if needed:

```powershell
python -m pip install numpy torch transformers
```

## Query the prebuilt index

From the repository root:

```powershell
python rag/rag_tool.py query "How do I train fishing?" -k 5
```

Show index metadata:

```powershell
python rag/rag_tool.py stats
```

Use `--json` for machine-readable results:

```powershell
python rag/rag_tool.py query "What are the requirements for Dragon Slayer?" --json
```

## Build a new index

Place an offline OSRS Wiki Markdown export in a folder, then run:

```powershell
python rag/rag_tool.py build --root C:\path\to\OSRS-Wiki --out rag/index
```

## Privacy

Retrieval and embedding run locally. Documents are not uploaded by the tool. The repository contains the generated index, not the original full wiki dump.

## Attribution

Wiki content originates from the Old School RuneScape Wiki and is licensed under CC BY-NC-SA 3.0. See the source wiki for current attribution and licensing details.
