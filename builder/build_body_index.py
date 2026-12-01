#!/usr/bin/env python3
"""Build a body-term index for the wiki so search can match article text, not just titles.

    python build_body_index.py --db /path/to/osrs_wiki.db --docs ../docs

Writes:
    docs/data/docids.json      array of slugs; index in the array is the document id
    docs/data/idx/<x>.json     {token: "id,id,id"} shard per leading character

Only discriminative terms are kept (df <= --max-df). Common words add bulk without improving
rank, and the title index already covers names.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import build_wiki  # noqa: E402  (reuse the text cleaner and slug rule)

STOP = set("""
a about above after again against all also am an and any are as at be because been before being
below between both but by can could did do does doing down during each few for from further had
has have having he her here hers herself him himself his how i if in into is it its itself just
me more most my myself no nor not now of off on once only or other our ours ourselves out over own
same she should so some such than that the their theirs them themselves then there these they this
those through to too under until up very was we were what when where which while who whom why will
with would you your yours yourself yourselves may must might shall one two three also however
""".split())


def fold(word: str) -> str:
    """Very light stemming: bars -> bar, bones -> bone. Must match worker/src/index.js."""
    if len(word) > 4 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def tokenize(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]{3,24}", text.lower())
    return {fold(w) for w in words if w not in STOP and not w.isdigit()}


def main() -> int:
    ap = argparse.ArgumentParser(description="Build the body-term index")
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--docs", type=Path, default=HERE.parent / "docs")
    ap.add_argument("--max-df", type=int, default=20000, help="drop terms appearing in more documents")
    ap.add_argument("--min-len", type=int, default=3)
    ap.add_argument("--max-postings", type=int, default=3000,
                    help="cap documents stored per term; huge postings add weight, not rank")
    args = ap.parse_args()

    con = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    rows = con.execute("SELECT title, text FROM pages WHERE text IS NOT NULL AND text != ''").fetchall()
    con.close()

    slugs: list[str] = []
    used: set[str] = set()
    postings: dict[str, list[int]] = defaultdict(list)
    doc_tokens: list[set[str]] = []

    for doc_id, (title, raw) in enumerate(rows):
        base = build_wiki.slugify(title)
        slug, n = base, 2
        while slug.lower() in used:
            slug = f"{base} ({n})"
            n += 1
        used.add(slug.lower())
        slugs.append(slug)

        text = build_wiki.clean_text(raw)
        tokens = tokenize(text)
        doc_tokens.append(tokens)
        for token in tokens:
            postings[token].append(doc_id)

    kept = {t: ids[: args.max_postings] for t, ids in postings.items()
            if 1 <= len(ids) <= args.max_df}
    shards: dict[str, dict[str, str]] = defaultdict(dict)
    for token, ids in kept.items():
        shards[token[0]][token] = ",".join(str(i) for i in ids)

    (args.docs / "data" / "idx").mkdir(parents=True, exist_ok=True)
    (args.docs / "data" / "docids.json").write_text(
        json.dumps(slugs, separators=(",", ":")), encoding="utf-8")

    total = 0
    for key, entries in shards.items():
        path = args.docs / "data" / "idx" / f"{key}.json"
        payload = json.dumps(entries, separators=(",", ":"))
        path.write_text(payload, encoding="utf-8")
        total += len(payload.encode("utf-8"))

    print(f"documents: {len(slugs):,}")
    print(f"terms total: {len(postings):,} | kept (df <= {args.max_df}): {len(kept):,}")
    print(f"shards: {len(shards)} | index size: {total / 1048576:.1f} MB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
