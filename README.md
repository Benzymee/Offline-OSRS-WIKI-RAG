# Offline OSRS Wiki RAG and archive

An offline copy of the Old School RuneScape Wiki in two shapes: a **browsable static site** that any browser, crawler or cloud AI agent can read, and a **local vector index** for running retrieval on your own machine.

| Use | Where | Needs |
|---|---|---|
| Cloud AI (Claude, ChatGPT, any agent) | `docs/` published on GitHub Pages | nothing local |
| A browser | `docs/index.html` | nothing |
| Local RAG with a local model | `rag/` | Python, torch, an embedding model |
| One-call search for agents | `worker/` | a Cloudflare account to deploy |
| Self-hosted search API | `deploy/server1/` | a Linux box with nginx (or use the Worker) |

**Live site: [benzymee.github.io/Offline-OSRS-WIKI-RAG](https://benzymee.github.io/Offline-OSRS-WIKI-RAG/)**

## Why a static site

A cloud model cannot read a repository. It reads a URL. The raw material is too large to hand over anyway — the database is 171 MB and the page dump is 109 MB, both beyond GitHub's 100 MB file cap, and far beyond any context window.

So the wiki is published as pages and an index, and an agent uses two requests:

1. fetch `data/index.json` once — 1.6 MB, every article as `[slug, title]`;
2. fetch `wiki/<slug>.html` for the few articles the question needs.

That replaces a local embedding model for most questions, and works with ChatGPT browsing, a Claude MCP connector, or any script.

## What is in `docs/`

| Path | Size | Contents |
|---|---|---|
| `docs/wiki/<slug>.html` | 105 MB total | 36,776 articles as readable HTML |
| `docs/data/index.json` | 1.6 MB | every title and slug |
| `docs/index.html` | 2 KB | search landing page |
| `docs/llms.txt` | 1 KB | layout and usage notes for agents |
| `docs/sitemap.xml` | 4 MB | 36,777 URLs |
| `docs/robots.txt` | 90 B | crawl policy |

Each article page is complete HTML: title, headings, lists, tables, and links to other articles resolved to local pages. No JavaScript is needed to read any of it.

### What the text edition loses

The source is wikitext, cleaned to readable prose. Templates and references are dropped, and simple link templates keep their text (`{{RSL|RuneScape}}` becomes "RuneScape"). Infobox fields — exact combat stats, item values, drop rates — do not survive that cleaning. For server-accurate numbers on the 2004 era, use the [2004scape archive](https://benzymee.github.io/2004-OSRS-WIKI-RAG/), which is extracted from game content rather than prose.

## Rebuilding the site

```powershell
python builder/build_wiki.py --db C:\path\to\osrs_wiki.db --out docs
```

The database needs a `pages(title, text)` table. `--limit N` builds a sample for testing.

## Local RAG

`rag/` holds a prebuilt vector index: 24,746 chunks from 4,113 articles of the Markdown export, embedded with `BAAI/bge-small-en-v1.5`.

```powershell
python -m pip install numpy torch transformers
python rag/rag_tool.py query "How do I train fishing?" -k 5
python rag/rag_tool.py stats
python rag/rag_tool.py query "What are the requirements for Dragon Slayer?" --json
```

Rebuild after changing the corpus:

```powershell
python rag/rag_tool.py build --root C:\path\to\wiki-markdown --out rag/index
```

`rag/README.md` documents the chunking, the English filter and the index format.

Note the coverage gap: the Markdown export behind the index is partial — it covers digits, `_`, A and B only — which is why the site is built from the database instead.

## One-call search API

An agent can ask a question instead of fetching a 1.6 MB index first. The API is live at
**https://benzymescripts.xyz/v1**, served from a sparse checkout of this repository at
`/opt/osrs-wiki/docs` on the VPS, behind nginx (`osrs-wiki-api.service` on 127.0.0.1:8799).
Install, refresh and verification notes: [`deploy/server1/README.md`](deploy/server1/README.md).

```text
GET /v1/search?q=where do I get runite bars  -> matches titles, then article text
GET /v1/page?slug=Runite_bar                 -> article as plain text
```

It is live: `/v1/health` reports 36,786 articles; warm searches answer in about 100 ms server-side.

History: `worker/` holds the earlier Cloudflare Worker that served the same routes on
`osrs-wiki.benzymeshcwge.site`. It still answers, but it is no longer the advertised endpoint -
the VPS copy is canonical, and `deploy/server1/` is what to update. Design and cost notes for that
route stay in `worker/SCOPE.md` and `worker/README.md`.

## Privacy

Embeddings and retrieval run locally; nothing is uploaded by the tools. The published site contains wiki text only, which the wiki already serves publicly.

## Attribution

Wiki content comes from the [Old School RuneScape Wiki](https://oldschool.runescape.wiki) under CC BY-NC-SA 3.0: attribution required, non-commercial use, share-alike. This repository redistributes text, not images or game assets.
