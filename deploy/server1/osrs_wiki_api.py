#!/usr/bin/env python3
"""Self-hosted OSRS wiki search API.

A stdlib-only port of the Offline-OSRS-WIKI-RAG Cloudflare worker
(worker/src/index.js), so the same /v1 endpoints can run on the VPS behind
nginx instead of a Cloudflare custom domain. Reads the archive that ships in
the repository:

    <root>/data/index.json    [[slug, title, title_lower], ...]
    <root>/data/docids.json   [slug, ...] indexed by doc id
    <root>/data/idx/<c>.json  {token: "id,id,id", ...}
    <root>/wiki/<slug>.html   rendered article

Routes (GET only):
    /v1/health                 index stats
    /v1/search?q=TEXT          JSON results with snippets
    /v1/page?slug=SLUG         text/plain article body

Environment:
    WIKI_ROOT   archive directory (default /opt/osrs-wiki/docs)
    WIKI_HOST   bind address (default 127.0.0.1)
    WIKI_PORT   port (default 8799)
    WIKI_SITE_URL  public archive URL used in result links
"""

from __future__ import annotations

import json
import math
import os
import re
import threading
import time
from html import unescape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

ROOT = os.environ.get("WIKI_ROOT", "/opt/osrs-wiki/docs")
HOST = os.environ.get("WIKI_HOST", "127.0.0.1")
PORT = int(os.environ.get("WIKI_PORT", "8799"))
SITE = os.environ.get(
    "WIKI_SITE_URL", "https://benzymee.github.io/Offline-OSRS-WIKI-RAG"
).rstrip("/")

INDEX_TTL = 3600
MAX_LIMIT = 50
MAX_QUERY = 200
MAX_PAGE_CHARS = 60000
SLUG_RE = re.compile(r"^[A-Za-z0-9_.()+\-]{1,200}$")
BLOCK_TAG_RE = re.compile(r"</?(?:p|h[1-6]|li|tr|div|br)[^>]*>", re.IGNORECASE)
TAG_RE = re.compile(r"<[^>]+>")
SCRIPT_RE = re.compile(r"<script[\s\S]*?</script>", re.IGNORECASE)
STYLE_RE = re.compile(r"<style[\s\S]*?</style>", re.IGNORECASE)
WORD_SPLIT_RE = re.compile(r"[^a-z0-9]+")

# Must match builder/build_body_index.py and worker/src/index.js.
STOP = set(
    (
        "a about above after again against all also am an and any are as at be "
        "because been before being below between both but by can could did do does "
        "doing down during each few for from further had has have having he her here "
        "hers herself him himself his how i if in into is it its itself just me more "
        "most my myself no nor not now of off on once only or other our ours ourselves "
        "out over own same she should so some such than that the their theirs them "
        "themselves then there these they this those through to too under until up "
        "very was we were what when where which while who whom why will with would "
        "you your yours yourself yourselves may must might shall one two three "
        "however get got give find make"
    ).split()
)


def fold(word: str) -> str:
    if len(word) > 4 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def tokenize(text: str) -> list[str]:
    out = []
    for token in WORD_SPLIT_RE.split(text.lower()):
        if 3 <= len(token) <= 24 and token not in STOP and not token.isdigit():
            out.append(fold(token))
    return out


def html_to_text(html: str) -> str:
    body = html.split("<article>", 1)[1] if "<article>" in html else html
    body = SCRIPT_RE.sub(" ", body)
    body = STYLE_RE.sub(" ", body)
    body = BLOCK_TAG_RE.sub("\n", body)
    body = TAG_RE.sub("", body)
    body = unescape(body)
    body = re.sub(r"[ \t]+", " ", body)
    body = re.sub(r"\n{3,}", "\n\n", body)
    return body.strip()


def snippet(text: str, tokens: list[str], width: int = 220) -> str:
    lower = text.lower()
    at = -1
    for token in tokens:
        found = lower.find(token)
        if found >= 0 and (at < 0 or found < at):
            at = found
    if at < 0:
        return text[:width].strip() + " …"
    start = max(0, at - 90)
    cut = re.sub(r"\s+", " ", text[start : start + width]).strip()
    return ("… " if start > 0 else "") + cut + " …"


class Store:
    """Lazily loaded archive files with a one-hour refresh, like the worker."""

    def __init__(self, root: str) -> None:
        self.root = root
        self.lock = threading.Lock()
        self._rows: list | None = None
        self._rows_at = 0.0
        self._docids: list | None = None
        self._docids_at = 0.0
        self._shards: dict[str, dict] = {}

    def _read_json(self, relative: str):
        with open(os.path.join(self.root, relative), encoding="utf-8") as handle:
            return json.load(handle)

    def rows(self) -> list:
        with self.lock:
            fresh = self._rows is not None and time.time() - self._rows_at < INDEX_TTL
            if not fresh:
                raw = self._read_json("data/search.json")
                self._rows = [
                    (row[0], row[1], row[2] if len(row) > 2 else row[1].lower())
                    for row in raw
                ]
                self._rows_at = time.time()
            return self._rows

    def docids(self) -> list:
        with self.lock:
            fresh = (
                self._docids is not None
                and time.time() - self._docids_at < INDEX_TTL
            )
            if not fresh:
                self._docids = self._read_json("data/docids.json")
                self._docids_at = time.time()
            return self._docids

    def shard(self, letter: str) -> dict:
        with self.lock:
            cached = self._shards.get(letter)
            if cached is not None:
                return cached
        try:
            data = self._read_json(f"data/idx/{letter}.json")
        except (OSError, ValueError):
            data = {}
        with self.lock:
            self._shards.setdefault(letter, data)
            return self._shards[letter]

    def article_text(self, slug: str) -> str | None:
        path = os.path.join(self.root, "wiki", f"{slug}.html")
        if not os.path.isfile(path):
            return None
        with open(path, encoding="utf-8") as handle:
            return html_to_text(handle.read())

    def stats(self) -> dict:
        at = self._rows_at or time.time()
        return {
            "ok": True,
            "articles": len(self.rows()),
            "cached_at": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(at)),
            "source": SITE,
        }


STORE = Store(ROOT)


def title_score(title_lower: str, tokens: list[str], query_lower: str) -> float:
    matched = sum(1 for token in tokens if token in title_lower)
    if matched == 0:
        return 0.0
    if len(tokens) >= 2 and matched < 2:
        return 0.0
    value = matched * 4.0
    if title_lower == query_lower:
        value += 100
    elif title_lower.startswith(query_lower):
        value += 40
    elif all(token in WORD_SPLIT_RE.split(title_lower) for token in tokens):
        value += 20
    value += max(0.0, 10 - len(title_lower) / 10)
    return value


def search_titles(rows: list, query: str, limit: int) -> list[dict]:
    query_lower = query.lower().strip()
    tokens = tokenize(query)
    if not tokens:
        return []
    hits = []
    for slug, title, lower in rows:
        value = title_score(lower, tokens, query_lower)
        if value > 0:
            hits.append({"slug": slug, "title": title, "score": value})
    hits.sort(key=lambda h: (-h["score"], len(h["title"]), h["title"].lower(), h["title"]))
    return hits[:limit]


def search_body(tokens: list[str], limit: int, rows: list) -> list[dict]:
    if not tokens:
        return []
    docids = STORE.docids()
    loaded = [STORE.shard(token[0]) for token in tokens]

    terms = []
    for token, shard in zip(tokens, loaded):
        posting = shard.get(token)
        if posting:
            terms.append((token, [int(part) for part in posting.split(",")]))
    if not terms:
        return []

    tally: dict[int, dict] = {}
    for _token, ids in terms:
        weight = 1 / math.log2(2 + len(ids))
        for doc_id in ids:
            entry = tally.get(doc_id)
            if entry:
                entry["matched"] += 1
                entry["score"] += weight
            else:
                tally[doc_id] = {"matched": 1, "score": weight}

    full = len(terms)
    pool = [item for item in tally.items() if item[1]["matched"] == full]
    if not pool:
        pool = [item for item in tally.items() if item[1]["matched"] >= max(1, full - 1)]
    if not pool:
        pool = list(tally.items())

    title_of = {slug: lower for slug, _title, lower in rows}
    ranked = []
    for doc_id, entry in pool:
        if doc_id >= len(docids):
            continue
        slug = docids[doc_id]
        title_lower = title_of.get(slug, "")
        title_hits = sum(1 for token in tokens if token in title_lower)
        ranked.append(
            {"slug": slug, "score": entry["score"] + title_hits * 0.6, "matched": "body"}
        )

    ranked.sort(key=lambda h: (-h["score"], len(h["slug"]), h["slug"].lower()))
    return [
        dict(hit, score=round(hit["score"] * 100) / 100) for hit in ranked[:limit]
    ]


class Handler(BaseHTTPRequestHandler):
    server_version = "osrs-wiki-api/1.0"

    def log_message(self, fmt: str, *args) -> None:  # keep the journal readable
        if os.environ.get("WIKI_VERBOSE"):
            super().log_message(fmt, *args)

    def _send(self, status: int, body: str, content_type: str, cache: str) -> None:
        payload = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", cache)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def json(self, payload: dict, status: int = 200, cache: str = "public, max-age=300"):
        self._send(
            status,
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
            "application/json; charset=utf-8",
            cache,
        )

    def error(self, message: str, status: int):
        return self.json({"error": message}, status, "no-store")

    def do_HEAD(self):  # noqa: N802 - http.server naming
        self.do_GET()

    def do_GET(self):  # noqa: N802 - http.server naming
        try:
            self.dispatch()
        except Exception:  # noqa: BLE001 - never drop the connection on a bad query
            import traceback

            traceback.print_exc()
            try:
                self.error("internal error", 500)
            except Exception:
                pass

    def dispatch(self):
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)
        started = time.time()

        if parsed.path == "/v1/health":
            try:
                return self.json(STORE.stats(), cache="public, max-age=60")
            except OSError as exc:
                return self.error(str(exc), 503)

        if parsed.path == "/v1/page":
            slug = (params.get("slug") or [""])[0].strip()
            if not SLUG_RE.match(slug):
                return self.error("invalid slug", 400)
            text = STORE.article_text(slug)
            if text is None:
                return self.error("article not found", 404)
            return self._send(
                200,
                text[:MAX_PAGE_CHARS],
                "text/plain; charset=utf-8",
                "public, max-age=3600",
            )

        if parsed.path == "/v1/search":
            query = (params.get("q") or [""])[0].strip()
            if not query:
                return self.error("missing q", 400)
            if len(query) > MAX_QUERY:
                return self.error("q too long", 400)
            try:
                limit = int((params.get("limit") or ["10"])[0])
            except ValueError:
                limit = 10
            limit = min(max(limit, 1), MAX_LIMIT)

            try:
                rows = STORE.rows()
            except OSError as exc:
                return self.error(str(exc), 503)

            tokens = tokenize(query)
            want_snippets = (params.get("snippets") or [""])[0] != "0"
            title_cap = limit if (params.get("titles") or [""])[0] == "1" else min(limit, 3)

            title_hits = [
                dict(hit, matched="title")
                for hit in search_titles(rows, query, title_cap)
            ]
            seen = {hit["slug"] for hit in title_hits}
            hits = list(title_hits)
            if len(title_hits) < limit:
                try:
                    extra = search_body(tokens, limit - len(title_hits), rows)
                    hits += [hit for hit in extra if hit["slug"] not in seen]
                except OSError:
                    pass

            title_by_slug = {slug: title for slug, title, _lower in rows}
            results = []
            for hit in hits:
                text = STORE.article_text(hit["slug"]) if want_snippets else None
                results.append(
                    {
                        "title": hit.get("title")
                        or title_by_slug.get(hit["slug"])
                        or hit["slug"],
                        "slug": hit["slug"],
                        "url": f"{SITE}/wiki/{hit['slug']}.html",
                        "matched": hit["matched"],
                        "snippet": snippet(text, tokens) if text else "",
                        "score": round(hit["score"] * 10) / 10,
                    }
                )

            return self.json(
                {
                    "query": query,
                    "took_ms": int((time.time() - started) * 1000),
                    "count": len(results),
                    "results": results,
                    "attribution": "Old School RuneScape Wiki, CC BY-NC-SA 3.0",
                }
            )

        return self.error("unknown route: try /v1/search?q=", 404)


def warm_up() -> None:
    """Load the index and every shard so the first visitor does not wait."""
    try:
        STORE.rows()
        STORE.docids()
        for letter in "abcdefghijklmnopqrstuvwxyz0123456789":
            STORE.shard(letter)
        print("archive warmed", flush=True)
    except Exception as exc:  # noqa: BLE001 - warm-up is best effort
        print(f"warm-up skipped: {exc}", flush=True)


def main() -> int:
    if not os.path.isdir(os.path.join(ROOT, "data")):
        print(f"archive not found at {ROOT}/data", flush=True)
        return 1
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    server.daemon_threads = True
    print(f"osrs wiki api on http://{HOST}:{PORT} serving {ROOT}", flush=True)
    threading.Thread(target=warm_up, daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
