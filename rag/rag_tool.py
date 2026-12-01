#!/usr/bin/env python3
"""
Local, English-only Retrieval-Augmented Generation (RAG) tool.

Turns a folder of documents into a searchable local RAG index and queries it.
Everything runs on this machine; nothing is uploaded anywhere. Non-English
documents are detected and skipped. All messages are in English.

Subcommands:
    build   Scan a folder, keep English documents, chunk, embed, save index.
    query   Search the index with a natural-language question.
    stats   Show information about the built index.

Retrieval uses dense embeddings from a local GGUF embedding model
(nomic-embed-text-v1.5 by default) via llama-cpp-python. Cosine similarity
over L2-normalized vectors. No network access is used at build or query time.

Examples (Windows PowerShell):
    python rag_tool.py build
    python rag_tool.py query "What is Tutorial Island?" -k 5
    python rag_tool.py stats
"""

from __future__ import annotations

import argparse
import json
import os
import re
import string
import sys
import time
import unicodedata
from pathlib import Path

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Document-like text extensions we ingest. Code and data formats are excluded.
INCLUDED_EXTS = {".md", ".markdown", ".mdx", ".txt", ".text", ".rst", ".adoc", ".org"}

# Directories pruned from the scan (any depth). Dot-directories are always pruned.
EXCLUDED_DIRS = {
    ".git", "__pycache__", "node_modules", ".venv", "venv", ".mypy_cache",
    ".pytest_cache", ".ruff_cache", ".tox", ".idea", ".vscode", ".ipynb_checkpoints",
    "rag", ".rag",                                  # our own output
    "log", "logs", "tool-output", "shell", "repos",  # scratch / infra, not knowledge
}

# Files never ingested.
EXCLUDED_FILES = {"requirements.txt", "requirements-dev.txt", "requirements.in"}

EMBED_DIM_DEFAULT = 768
BATCH = 32
N_CTX = 2048
MAX_CHARS = 1800
OVERLAP = 150

QUERY_PREFIX_NOMIC = "search_query: "
DOC_PREFIX_NOMIC = "search_document: "
QUERY_PREFIX_BGE = "Represent this sentence for searching relevant passages: "

# Common English function words used as a lightweight language signal.
ENGLISH_STOPWORDS = frozenset("""
a about above after again against all am an and any are aren't as at be because been before
being below between both but by can can't cannot could couldn't did didn't do does doesn't
doing don't down during each few for from further had hadn't has hasn't have haven't having
he he'd he'll he's her here here's hers herself him himself his how how's i i'd i'll i'm
i've if in into is isn't it it's its itself let's me more most mustn't my myself no nor not
of off on once only or other ought our ours ourselves out over own same shan't she she'd
she'll she's should shouldn't so some such than that that's the their theirs them themselves
then there there's these they they'd they'll they're they've this those through to too under
until up very was wasn't we we'd we'll we're we've were weren't what what's when when's
where where's which while who who's whom why why's will with won't would wouldn't you you'd
you'll you're you've your yours yourself yourselves
""".split())

ASCII_LETTERS = set(string.ascii_letters)

# Common function words in other languages, used to reject non-English prose.
# (Script checks already reject non-Latin writing systems; words that are also
# English, e.g. "in"/"no", are omitted to avoid false rejections.)
FOREIGN_STOPWORDS = frozenset("""
und oder nicht ist sind mit für eine einen einem einer der die das den dem des zu im
auf von aus bei nach über durch auch wenn als noch schon mehr sehr werden wird haben
hat kann muss soll darf wurde wurden sich sie er ich du wir ihr
le la les des du de un une et est sont pas pour dans sur avec comme plus mais qui que
ce cette ces se son sa ses au aux en il elle nous vous ils elles ne ou où dont très
el los las una uno y son por para con como más pero qué cuando donde porque muy
ya está esto esta este estos estas hay sí se lo su sus al del
il lo una sono più ma che quando dove perché molto già
os um uma é são por para com como mais mas quando onde porque muito já
het een zijn voor met ook niet maar wat wanneer waar omdat
""".split())


# ---------------------------------------------------------------------------
# English-only detection
# ---------------------------------------------------------------------------

FRONTMATTER_RE = re.compile(r"\A﻿?---[ \t]*\n.*?\n(?:---|\.\.\.)[ \t]*\n?", re.S)
CODE_FENCE_RE = re.compile(r"```.*?```|~~~.*?~~~", re.S)
INLINE_CODE_RE = re.compile(r"`[^`\n]*`")
HTML_TAG_RE = re.compile(r"<[^>]+>")
URL_RE = re.compile(r"https?://\S+|www\.\S+|\S+@\S+\.\S+")
MD_LINK_RE = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
MD_REF_RE = re.compile(r"!?\[([^\]]*)\]\[[^\]]*\]")
MD_SYMBOL_RE = re.compile(r"[#*_>~|`\[\](){}+\\^=-]")
WORD_RE = re.compile(r"[A-Za-z][A-Za-z'-]*")


def _strip_markdown_noise(text: str) -> str:
    """Remove code, URLs, markup and symbols to expose natural-language words."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = FRONTMATTER_RE.sub(" ", text)
    text = CODE_FENCE_RE.sub(" ", text)
    text = INLINE_CODE_RE.sub(" ", text)
    text = MD_LINK_RE.sub(r"\1", text)
    text = MD_REF_RE.sub(r"\1", text)
    text = URL_RE.sub(" ", text)
    text = HTML_TAG_RE.sub(" ", text)
    text = MD_SYMBOL_RE.sub(" ", text)
    return text


def _is_latin(ch: str) -> bool:
    return unicodedata.name(ch, "").startswith("LATIN")


def is_english(text: str, min_letters: int = 24, min_words: int = 8) -> bool:
    """
    Heuristic, dependency-free English-only check.

    Rejects text with heavy non-ASCII / non-Latin content (other scripts),
    rejects non-Latin scripts outright, and requires at least one common
    English function word once there are enough words. Short snippets are
    accepted only if they are pure ASCII. Heuristic by design; callers log
    every rejected document.
    """
    if not text or not text.strip():
        return False

    t = _strip_markdown_noise(text)

    letters = [c for c in t if c.isalpha()]
    n = len(letters)
    if n == 0:
        return False

    ascii_count = sum(1 for c in letters if c in ASCII_LETTERS)
    ascii_ratio = ascii_count / n
    non_latin = sum(1 for c in letters if not _is_latin(c))

    # Reject heavy non-Latin scripts (CJK, Cyrillic, Arabic, Hebrew, ...).
    if non_latin / n > 0.05:
        return False

    words = WORD_RE.findall(t.lower())
    wc = len(words)

    # Very short snippets: accept only if pure ASCII.
    if n < min_letters or wc < 3:
        return ascii_ratio == 1.0 and non_latin == 0

    # Borderline non-ASCII spelling => require pure ASCII letters.
    if ascii_ratio < 0.80:
        return False

    # English-only: reject text that carries clear non-English (Latin-script)
    # function words and no English ones. English prose needs no English
    # stopword requirement, so lists, tables and short pages are kept.
    if wc >= min_words:
        hits_english = len(set(words) & ENGLISH_STOPWORDS)
        hits_foreign = len(set(words) & FOREIGN_STOPWORDS)
        if hits_foreign > hits_english:
            return False

    return True


def is_foreign(text: str) -> bool:
    """
    Lightweight per-chunk check: True only if the chunk is clearly NOT English
    script (non-Latin scripts, or heavy non-ASCII). Assumes the containing
    document already passed is_english; does not demand an English stopword,
    so English lists, tables and code fragments are kept.
    """
    t = _strip_markdown_noise(text)
    letters = [c for c in t if c.isalpha()]
    n = len(letters)
    if n == 0:
        return False
    non_latin = sum(1 for c in letters if not _is_latin(c))
    if non_latin / n > 0.05:
        return True
    ascii_count = sum(1 for c in letters if c in ASCII_LETTERS)
    if ascii_count / n < 0.80:
        return True
    return False


# ---------------------------------------------------------------------------
# Markdown parsing & chunking
# ---------------------------------------------------------------------------

HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
FENCE_RE = re.compile(r"^\s*(```|~~~)")


def strip_frontmatter(text: str) -> str:
    return FRONTMATTER_RE.sub("", text, count=1)


def doc_title(text: str, fallback: str) -> str:
    m = re.match(r"﻿?---[ \t]*\n(.*?)\n(?:---|\.\.\.)", text, re.S)
    if m:
        tm = re.search(r"^title[ \t]*:[ \t]*(.+?)[ \t]*$", m.group(1), re.M)
        if tm:
            return tm.group(1).strip().strip("'\"").strip()
    body = strip_frontmatter(text)
    h = re.search(r"^#[ \t]+(.+?)[ \t]*$", body, re.M)
    if h:
        return re.sub(r"[*_`]", "", h.group(1)).strip()
    return fallback


def split_sections(text: str, doc_name: str) -> list[tuple[str, str]]:
    """
    Split markdown into (heading_path, body) sections, ignoring '#' inside
    fenced code blocks. Text before the first heading is kept under the doc
    title. Returns sections with non-empty bodies.
    """
    lines = strip_frontmatter(text).splitlines()
    sections: list[tuple[str, str]] = []
    stack: list[tuple[int, str]] = []          # (level, title)
    cur_heading: str | None = None
    cur: list[str] = []
    in_fence = False
    fence_marker = ""

    def heading_path() -> str:
        return " > ".join(t for _, t in stack) if stack else doc_name

    def flush() -> None:
        body = "\n".join(cur).strip("\n").strip()
        if body.strip():
            sections.append((cur_heading or heading_path() or doc_name, body))

    for line in lines:
        fm = FENCE_RE.match(line)
        if fm:
            marker = fm.group(1)
            if not in_fence:
                in_fence = True
                fence_marker = marker
            elif marker == fence_marker:
                in_fence = False
            cur.append(line)
            continue

        m = HEADING_RE.match(line) if not in_fence else None
        if m:
            flush()
            cur = []
            level = len(m.group(1))
            title = re.sub(r"[*_`]", "", m.group(2)).strip()
            stack[:] = [s for s in stack if s[0] < level]
            stack.append((level, title))
            cur_heading = heading_path()
        else:
            cur.append(line)

    flush()
    return sections


def chunk_text(text: str, max_chars: int = MAX_CHARS, overlap: int = OVERLAP) -> list[str]:
    """Sliding-window chunker with soft breaks on paragraph/line/sentence/space."""
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not text:
        return []
    if len(text) <= max_chars:
        return [text]

    chunks: list[str] = []
    i, n = 0, len(text)
    while i < n:
        end = min(i + max_chars, n)
        if end < n:
            window = text[i:end]
            break_at = max(
                window.rfind("\n\n"),
                window.rfind("\n"),
                window.rfind(". "),
                window.rfind("! "),
                window.rfind("? "),
                window.rfind(" "),
            )
            if break_at > max_chars * 0.5:
                end = i + break_at + 1
        chunk = text[i:end].strip()
        if chunk:
            chunks.append(chunk)
        if end >= n:
            break
        i = max(end - overlap, i + 1)
    return chunks


# ---------------------------------------------------------------------------
# Corpus scanning
# ---------------------------------------------------------------------------

def read_text(path: Path) -> str:
    data = path.read_bytes()
    text = data.decode("utf-8", errors="replace").lstrip("﻿")
    # Normalize line endings (Windows CRLF / old CR) to '\n'.
    return text.replace("\r\n", "\n").replace("\r", "\n")


def scan_corpus(root: Path, out_dir: Path, included_exts: set[str]):
    """Yield source file paths, pruning excluded directories."""
    root = root.resolve()
    out_dir = out_dir.resolve()
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath).resolve()
        # prune
        dirnames[:] = [
            d for d in dirnames
            if d not in EXCLUDED_DIRS
            and not d.startswith(".")
            and (here / d).resolve() != out_dir
        ]
        if here == out_dir or out_dir in here.parents:
            dirnames[:] = []
            continue
        for name in filenames:
            p = here / name
            if name in EXCLUDED_FILES:
                continue
            if name.lower().startswith("opencode.db"):
                continue
            if p.suffix.lower() not in included_exts:
                continue
            if p.resolve() == out_dir or out_dir in p.parents:
                continue
            yield p


# ---------------------------------------------------------------------------
# Embedding backends (local only: torch + transformers, or llama-cpp GGUF)
# ---------------------------------------------------------------------------

def find_embedding_model() -> Path:
    """Locate a local GGUF embedding model; RAG_EMBED_MODEL(_PATH) overrides."""
    for env in ("RAG_EMBED_MODEL", "RAG_EMBED_MODEL_PATH"):
        v = os.environ.get(env)
        if v:
            p = Path(v).expanduser()
            if p.exists():
                return p.resolve()
            raise FileNotFoundError(f"{env}={v} does not exist")

    home = Path.home()
    nomic_rel = Path("nomic-ai/nomic-embed-text-v1.5-GGUF/nomic-embed-text-v1.5.Q4_K_M.gguf")
    known = [
        home / ".lmstudio/.internal/bundled-models" / nomic_rel,
        home / ".lmstudio/apps/bionic/.internal/bundled-models" / nomic_rel,
    ]
    for c in known:
        if c.exists():
            return c.resolve()

    # Fall back to a shallow search in known model homes (never the whole disk).
    search_bases = [home / ".lmstudio", home / ".cache" / "huggingface", home / ".unsloth"]
    for base in search_bases:
        if not base.exists():
            continue
        for p in base.rglob("*.gguf"):
            n = p.name.lower()
            if "embed" in n and "abliterated" not in n:
                return p.resolve()

    raise FileNotFoundError(
        "No local GGUF embedding model found. Set RAG_EMBED_MODEL to a .gguf "
        "embedding model (e.g. nomic-embed-text-v1.5.Q4_K_M.gguf)."
    )


def _normalize(arr):
    import numpy as np
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return arr / norms


class LlamaEmbedder:
    """Thin wrapper around llama-cpp-python embeddings (local GGUF model)."""

    def __init__(self, model_path: Path, n_ctx: int = N_CTX):
        try:
            from llama_cpp import Llama
        except ImportError as e:  # pragma: no cover
            raise ImportError(
                "llama-cpp-python is required. Install it with: pip install llama-cpp-python"
            ) from e

        self.model_path = model_path
        self.backend = "llama"
        self.model = str(model_path)               # GGUF path for meta
        self.model_name = model_path.name
        name = model_path.name.lower()
        self.is_nomic = "nomic" in name
        self.is_bge = "bge" in name
        self.doc_prefix = DOC_PREFIX_NOMIC if self.is_nomic else ""
        self.query_prefix = (
            QUERY_PREFIX_NOMIC if self.is_nomic
            else QUERY_PREFIX_BGE if self.is_bge
            else ""
        )
        self.llm = Llama(
            model_path=str(model_path),
            embedding=True,
            n_ctx=n_ctx,
            n_threads=os.cpu_count() or 4,
            verbose=False,
        )
        self.dim: int | None = None

    def embed(self, texts: list[str], kind: str = "document"):
        import numpy as np

        if kind == "query":
            prefix = self.query_prefix
        else:
            prefix = self.doc_prefix

        out: list[list[float]] = []
        for i in range(0, len(texts), BATCH):
            batch = [(prefix + t) for t in texts[i:i + BATCH]]
            batch = [b if b.strip() else " " for b in batch]
            vecs = self.llm.embed(batch)
            out.extend(vecs)

        arr = np.asarray(out, dtype=np.float32)
        if arr.ndim == 1:  # single vector safety
            arr = arr.reshape(1, -1)
        self.dim = int(arr.shape[1]) if arr.size else (self.dim or EMBED_DIM_DEFAULT)
        return _normalize(arr)


# Default fast local backend: BGE-small-en-v1.5 via torch + transformers on GPU.
BGE_MODEL_ID = "BAAI/bge-small-en-v1.5"


class TorchEmbedder:
    """
    BGE-small-en-v1.5 via torch + transformers. Runs locally; uses CUDA if
    available. CLS pooling + L2 normalization, per the BGE model card.
    Doc prefix: none. Query prefix: QUERY_PREFIX_BGE. dim=384.
    """

    backend = "torch"
    doc_prefix = ""
    query_prefix = QUERY_PREFIX_BGE

    def __init__(self, model_id: str = BGE_MODEL_ID, device: str | None = None, batch: int = 64):
        try:
            import torch
            from transformers import AutoModel, AutoTokenizer
        except ImportError as e:  # pragma: no cover
            raise ImportError(
                "torch and transformers are required for the torch backend. "
                "Install with: pip install torch transformers"
            ) from e

        self.torch = torch
        self.model_id = model_id
        self.model = model_id                      # canonical id for meta
        self.model_name = model_id.split("/")[-1]
        self.backend = "torch"
        self.device = device or ("cuda" if torch.cuda.is_available() else "cpu")
        self.batch = batch
        self.tokenizer = AutoTokenizer.from_pretrained(model_id)
        self.torch_model = AutoModel.from_pretrained(model_id).to(self.device).eval()
        self.dim: int | None = None

    def embed(self, texts: list[str], kind: str = "document"):
        import numpy as np

        prefix = self.query_prefix if kind == "query" else self.doc_prefix
        torch = self.torch
        out = []
        for i in range(0, len(texts), self.batch):
            batch = [(prefix + t) for t in texts[i:i + self.batch]]
            batch = [b if b.strip() else " " for b in batch]
            enc = self.tokenizer(
                batch, padding=True, truncation=True, max_length=N_CTX_TORCH,
                return_tensors="pt",
            ).to(self.device)
            with torch.no_grad():
                output = self.torch_model(**enc).last_hidden_state
            cls = output[:, 0]  # CLS token
            emb = torch.nn.functional.normalize(cls, p=2, dim=1)
            out.append(emb.float().cpu().numpy())

        arr = np.concatenate(out, axis=0) if out else np.zeros((0, 0), dtype=np.float32)
        arr = arr.astype(np.float32)
        if arr.ndim == 1:
            arr = arr.reshape(1, -1)
        self.dim = int(arr.shape[1]) if arr.size else self.dim
        return _normalize(arr)


# torch embeddings truncate at 512 tokens; chunks are sized to fit.
N_CTX_TORCH = 512


def make_embedder(backend: str | None = None):
    """
    Build an embedder. backend: 'auto' (default), 'torch', 'llama'.
    'auto' prefers the fast local torch + BGE backend and falls back to a
    local llama-cpp GGUF model. Everything stays on this machine.
    RAG_BACKEND env var overrides.
    """
    backend = (backend or os.environ.get("RAG_BACKEND", "auto")).lower()

    if backend in ("auto", "torch"):
        try:
            model_id = os.environ.get("RAG_TORCH_MODEL", BGE_MODEL_ID)
            emb = TorchEmbedder(model_id)
            print(f"[embed] backend=torch model={model_id} device={emb.device}", file=sys.stderr)
            return emb
        except Exception as e:
            if backend == "torch":
                raise
            print(f"[embed] torch backend unavailable ({e}); falling back to llama GGUF",
                  file=sys.stderr)

    model_path = find_embedding_model()
    print(f"[embed] backend=llama model={model_path}", file=sys.stderr)
    return LlamaEmbedder(model_path)


def embedder_from_meta(meta: dict):
    """Reconstruct the embedder used to build an index."""
    backend = meta.get("backend")
    if backend == "torch":
        model_id = meta.get("model", BGE_MODEL_ID)
        return TorchEmbedder(model_id)
    # llama backend: meta['model'] is a GGUF path
    return LlamaEmbedder(Path(meta["model"]))


# ---------------------------------------------------------------------------
# Index build
# ---------------------------------------------------------------------------

def build_index(root: Path, out_dir: Path, max_chars: int, overlap: int,
                included_exts: set[str], limit: int | None) -> dict:
    import numpy as np

    root = root.resolve()
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    t0 = time.time()
    embedder = make_embedder()

    chunks_path = out_dir / "chunks.jsonl"
    vectors_path = out_dir / "vectors.npy"
    meta_path = out_dir / "meta.json"
    report_path = out_dir / "build_report.json"

    sources = sorted(scan_corpus(root, out_dir, included_exts))
    if limit:
        sources = sources[:limit]

    stats = {
        "files_scanned": len(sources),
        "files_included": 0,
        "files_skipped_empty": 0,
        "files_skipped_non_english": 0,
        "chunks": 0,
        "chunks_dropped_non_english": 0,
        "skipped_non_english_files": [],
    }

    chunk_records: list[dict] = []
    embed_inputs: list[str] = []

    print(f"[build] scanning {len(sources)} candidate files under {root}", file=sys.stderr)

    for idx, path in enumerate(sources, 1):
        try:
            raw = read_text(path)
        except OSError as e:
            print(f"[build] cannot read {path}: {e}", file=sys.stderr)
            stats["files_skipped_empty"] += 1
            continue

        if not raw.strip():
            stats["files_skipped_empty"] += 1
            continue

        resolved = path.resolve()
        try:
            rel = str(resolved.relative_to(root))
        except ValueError:
            rel = str(resolved)

        if not is_english(raw):
            stats["files_skipped_non_english"] += 1
            if len(stats["skipped_non_english_files"]) < 200:
                stats["skipped_non_english_files"].append(rel)
            print(f"[build] skip non-English: {rel}", file=sys.stderr)
            continue

        title = doc_title(raw, path.stem)
        sections = split_sections(raw, title)

        doc_chunk_count = 0
        for heading, body in sections:
            for piece in chunk_text(body, max_chars=max_chars, overlap=overlap):
                if is_foreign(piece):
                    stats["chunks_dropped_non_english"] += 1
                    continue
                context_bits = [title]
                if heading and heading != title:
                    context_bits.append(heading)
                embed_input = "\n".join(context_bits) + "\n\n" + piece
                record = {
                    "id": len(chunk_records),
                    "source": rel,
                    "title": title,
                    "heading": heading,
                    "chunk_index": doc_chunk_count,
                    "text": piece,
                }
                chunk_records.append(record)
                embed_inputs.append(embed_input)
                doc_chunk_count += 1

        if doc_chunk_count:
            stats["files_included"] += 1
        else:
            stats["files_skipped_empty"] += 1

        if idx % 250 == 0:
            print(f"[build] processed {idx}/{len(sources)} files, "
                  f"{len(chunk_records)} chunks", file=sys.stderr)

    stats["chunks"] = len(chunk_records)

    print(f"[build] embedding {len(embed_inputs)} chunks ...", file=sys.stderr)
    if embed_inputs:
        vectors = embedder.embed(embed_inputs, kind="document")
    else:
        vectors = np.zeros((0, EMBED_DIM_DEFAULT), dtype=np.float32)

    dim = int(vectors.shape[1]) if vectors.size else (embedder.dim or EMBED_DIM_DEFAULT)

    # write outputs
    with chunks_path.open("w", encoding="utf-8") as f:
        for rec in chunk_records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    np.save(vectors_path, vectors)

    meta = {
        "version": 1,
        "language": "english-only",
        "root": str(root),
        "backend": embedder.backend,
        "model": embedder.model,
        "model_name": embedder.model_name,
        "dim": dim,
        "num_chunks": len(chunk_records),
        "num_docs": stats["files_included"],
        "max_chars": max_chars,
        "overlap": overlap,
        "doc_prefix": embedder.doc_prefix,
        "query_prefix": embedder.query_prefix,
        "created_unix": int(time.time()),
    }
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")

    report = {**meta, **stats, "seconds": round(time.time() - t0, 2),
              "chunks_path": str(chunks_path), "vectors_path": str(vectors_path)}
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"[build] done: {stats['files_included']} docs, {len(chunk_records)} chunks, "
          f"dim={dim}, {report['seconds']}s", file=sys.stderr)
    print(f"[build] outputs in {out_dir}", file=sys.stderr)
    return report


# ---------------------------------------------------------------------------
# Query
# ---------------------------------------------------------------------------

def load_index(out_dir: Path):
    import numpy as np

    meta = json.loads((out_dir / "meta.json").read_text(encoding="utf-8"))
    vectors = np.load(out_dir / "vectors.npy")
    chunks: list[dict] = []
    with (out_dir / "chunks.jsonl").open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                chunks.append(json.loads(line))
    return meta, vectors, chunks


def query_index(out_dir: Path, query: str, top_k: int, min_score: float):
    import numpy as np

    meta, vectors, chunks = load_index(out_dir)
    if not chunks or vectors.size == 0:
        return meta, []

    embedder = embedder_from_meta(meta)
    q = embedder.embed([query], kind="query")[0]

    sims = vectors @ q  # vectors and q are L2-normalized => cosine similarity
    k = min(top_k, len(chunks))
    if k <= 0:
        return meta, []

    idx = np.argpartition(-sims, k - 1)[:k]
    idx = idx[np.argsort(-sims[idx])]

    results = []
    for i in idx:
        score = float(sims[int(i)])
        if score < min_score:
            continue
        rec = chunks[int(i)]
        results.append({**rec, "score": score})
    return meta, results


def print_results(query: str, meta: dict, results: list[dict], snippet_chars: int = 400) -> None:
    print(f"Query: {query}")
    print(f"Index: {meta.get('num_chunks')} chunks from {meta.get('num_docs')} docs "
          f"({meta.get('model_name')}, English-only)")
    print("-" * 70)
    if not results:
        print("No results.")
        return
    for rank, r in enumerate(results, 1):
        snippet = re.sub(r"\s+", " ", r["text"]).strip()
        if len(snippet) > snippet_chars:
            snippet = snippet[:snippet_chars].rstrip() + " ..."
        print(f"\n[{rank}] score={r['score']:.4f}")
        print(f"    source : {r['source']}")
        print(f"    title  : {r['title']}")
        if r.get("heading"):
            print(f"    heading: {r['heading']}")
        print(f"    text   : {snippet}")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def default_root() -> Path:
    # rag/ lives inside the corpus folder; root is its parent.
    return Path(__file__).resolve().parent.parent


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="rag_tool.py",
        description="Local, English-only RAG over a folder. Everything runs on this machine.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    b = sub.add_parser("build", help="Scan, filter English, chunk, embed, save index.")
    b.add_argument("--root", type=Path, default=default_root(),
                   help="Folder to ingest (default: parent of this rag/ folder).")
    b.add_argument("--out", type=Path, default=None,
                   help="Output index directory (default: <root>/rag/index).")
    b.add_argument("--max-chars", type=int, default=MAX_CHARS, help="Max chars per chunk.")
    b.add_argument("--overlap", type=int, default=OVERLAP, help="Overlap chars between chunks.")
    b.add_argument("--exts", default=",".join(sorted(INCLUDED_EXTS)),
                   help="Comma-separated included extensions.")
    b.add_argument("--limit", type=int, default=None, help="Only process first N files (testing).")

    q = sub.add_parser("query", help="Search the index.")
    q.add_argument("query", help="Natural-language question.")
    q.add_argument("-k", "--top-k", type=int, default=5, help="Number of results.")
    q.add_argument("--min-score", type=float, default=0.0, help="Drop results below this score.")
    q.add_argument("--root", type=Path, default=default_root(), help="Corpus root (for index location).")
    q.add_argument("--out", type=Path, default=None, help="Index directory (default: <root>/rag/index).")
    q.add_argument("--json", action="store_true", help="Emit JSON instead of text.")
    q.add_argument("--snippet", type=int, default=400, help="Snippet length in text output.")

    s = sub.add_parser("stats", help="Show index metadata.")
    s.add_argument("--root", type=Path, default=default_root(), help="Corpus root.")
    s.add_argument("--out", type=Path, default=None, help="Index directory (default: <root>/rag/index).")

    args = parser.parse_args(argv)

    def out_dir(root: Path, out: Path | None) -> Path:
        return (out if out is not None else (root / "rag" / "index")).resolve()

    if args.command == "build":
        root = args.root.resolve()
        out = out_dir(root, args.out)
        exts = {e.strip().lower() if e.strip().startswith(".") else "." + e.strip().lower()
                for e in args.exts.split(",") if e.strip()}
        report = build_index(root, out, args.max_chars, args.overlap, exts, args.limit)
        print(json.dumps({
            "files_included": report["files_included"],
            "files_skipped_non_english": report["files_skipped_non_english"],
            "files_skipped_empty": report["files_skipped_empty"],
            "chunks": report["chunks"],
            "dim": report["dim"],
            "out": str(out),
        }, indent=2))
        return 0

    if args.command == "query":
        out = out_dir(args.root.resolve(), args.out)
        meta, results = query_index(out, args.query, args.top_k, args.min_score)
        if args.json:
            print(json.dumps({"query": args.query, "meta": meta, "results": results},
                             ensure_ascii=False, indent=2))
        else:
            print_results(args.query, meta, results, args.snippet)
        return 0

    if args.command == "stats":
        out = out_dir(args.root.resolve(), args.out)
        meta = json.loads((out / "meta.json").read_text(encoding="utf-8"))
        print(json.dumps(meta, indent=2, ensure_ascii=False))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
