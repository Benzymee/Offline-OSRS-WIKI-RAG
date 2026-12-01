# Scope: server-side `?q=` search for the wiki archive

Goal: let a cloud agent (ChatGPT Action, Claude connector, plain script) answer a wiki question
in **one HTTP call**, instead of fetching a 1.6 MB index and choosing titles itself.

Status: scoped, MVP implemented in this folder, not yet deployed (needs a Cloudflare account).

## Why a worker at all

GitHub Pages serves files; it cannot run code. Everything today is client-side:

| Today | Cost to the agent |
|---|---|
| `GET /data/index.json` (1.6 MB) | one large fetch, then it must pick titles by itself |
| `GET /wiki/<slug>.html` | one fetch per article, HTML to parse |

Two problems: the agent has to *decide* which article to read from titles alone, and it parses
HTML for every lookup. A server endpoint fixes both — it does the matching and returns text.

## Options considered

| Option | One-call search | Cost | Verdict |
|---|---|---|---|
| Pagefind / Lunr in the browser | ❌ runs in JS, agents cannot execute it | free | good for humans, useless for agents |
| GitHub Actions → static JSON per query | ❌ impossible, queries are open-ended | — | rejected |
| **Cloudflare Worker** | ✅ | free tier (100k req/day) | **chosen** |
| Deno Deploy / Vercel Edge | ✅ | free tier | viable fallback; worker chosen for the free egress model |
| Cloudflare D1 + FTS5 | ✅ | free tier 5 GB | heavier: FTS5 support is limited, adds a build step |
| Self-hosted + tunnel | ✅ | needs a machine on | defeats the purpose |

## Design

The worker bundles **no data**. It reads the published Pages site, which stays the single source
of truth, and keeps a hot copy in the isolate's memory.

```
agent ──GET /v1/search?q=──▶ worker ──(cold start, once)──▶ Pages: /data/search.json (2.3 MB)
                                  │
                                  ├─ score titles in memory (~3 ms)
                                  ├─ for top-N: fetch /wiki/<slug>.html ──▶ strip tags ──▶ snippet
                                  └─ JSON reply
```

### Endpoints

| Route | Returns |
|---|---|
| `GET /v1/search?q=TEXT&limit=10` | `{query, took_ms, count, results:[{title, slug, url, snippet, score}]}` |
| `GET /v1/page?slug=SLUG` | `text/plain` article body, 60 KB cap — for agents that want to read the whole page |
| `GET /v1/health` | index size, build age, edition |

Errors are JSON with a status code: `400` missing/oversized `q`, `404` unknown slug,
`429` over the per-IP limit.

### Index format

`docs/data/search.json`: `[[slug, title, title_lower], ...]` for all 36,786 articles.
Lowercased titles are precomputed at build time — doing it per request would cost more CPU
than the free tier allows.

Precomputed lowercase takes the file from 1.6 MB to ~2.3 MB raw, ~600 KB gzipped, fetched once
per isolate and cached in module scope.

### Measured

Deployed at `https://osrs-wiki.benzymeshcwge.site` on a custom domain. The `workers.dev`
hostname is disabled (`workers_dev = false` implicitly, via the custom domain route), so the
Cloudflare account subdomain never appears in a public URL.

| Path | Live latency |
|---|---|
| `/v1/health` after idle (index fetch, 2.4 MB) | 2.5 s |
| `/v1/search`, `snippets=0` | 245?257 ms |
| `/v1/search` with snippets, 5 results | 270?550 ms |
| `/v1/page` | 365 ms |

Local harness, same data, warm process: 15 ms for a search without snippets and 34?60 ms with
them, which is the floor without network. The live figures are dominated by edge-to-Pages
fetches and isolate recycling at low traffic; the Cache API absorbs repeats in a busy colo.
Snippet fetches run in parallel, so a reply waits on the slowest article, not the sum.

### Ranking (MVP)

1. All query tokens must appear in the title (AND).
2. Score: exact title match ≫ prefix match ≫ token-position match ≫ plain substring.
3. Tie-break by shorter title, then alphabetical — stable and explainable.

Titles are matched first (they are the strongest signal), then article text fills the remaining
slots. Body search runs as an AND over folded query terms, ranked by inverse document frequency
with a title-overlap boost, falling back to all-but-one and then to the rarest term alone, so a
common word can never flood the results.

### Caching and limits

- Article fetches use the Cache API, 1 hour TTL, so repeated lookups cost no Pages egress.
- The index is cached per isolate in module scope; a cold start pays one 600 KB gzip fetch.
- `limit` clamped to 50. `q` capped at 200 characters.
- Suggested Cloudflare rate limit: 60 requests/minute per IP, free rule.

### Cost

| Volume | Workers | Pages egress | Total |
|---|---|---|---|
| 10k searches/day | free tier | ~0 (cache hits) | $0 |
| 100k/day | free tier boundary | free | $0 |
| 1M/day | $5/mo plan | free | $5/mo |

Snippets come from cached article fetches, so egress stays at Pages' free 1 GB/bandwidth tier in
practice; the Cache API absorbs repeats.

## Security and policy

- No credentials, no user data, no logging of queries beyond Cloudflare's default analytics.
- Read-only: two GET routes, no writes, no SSRF surface (`slug` is validated against
  `^[A-Za-z0-9_.()+-]+$` and always resolved under the fixed Pages origin).
- Optional shared token (`WORKER_TOKEN` var) if the endpoint should not be public; the OpenAPI
  schema then uses an API-key security scheme.
- Content licence is unchanged: wiki text under CC BY-NC-SA 3.0, attribution in every reply.
  The worker must not be used commercially without checking that licence.

## Rollout

| Phase | Work | Acceptance |
|---|---|---|
| 1. MVP (this folder) | worker, index file, OpenAPI schema, deploy notes | `curl "…/v1/search?q=rune scimitar"` returns the article in < 400 ms cold, < 80 ms warm |
| 2. Client wiring | ChatGPT Action from `openapi.json`; Claude connector or MCP wrapper | agent answers "where do I get runite bars" from one call |
| 3. Body search | ? done as static shards under `docs/data/idx/` (12 MB, no R2 needed) | "where do I get runite bars" ranks **Runite bar**; "best food for bossing" ranks **Food/Fast foods** |
| 4. Optional | Pagefind for humans on the static site | in-browser search without the worker |

### Effort

- Phase 1: **already written** — deploy is `wrangler deploy` (10 minutes, needs a Cloudflare login).
- Phase 2: 20 minutes per client (paste schema, set URL).
- Phase 3: half a day (build the shard index, add the lookup path, tune).

## Risks

| Risk | Mitigation |
|---|---|
| 2.3 MB cold fetch on first request per isolate | gzip ~600 KB; keep-alive traffic keeps isolates warm; Cache API second layer |
| Titles rarely contain the answer ("where do I get X") | body index shipped: `/data/idx/<letter>.json`, 12 MB total, fetched per first letter and cached |
| Free tier CPU (10 ms) exceeded by scanning 36.8k titles | precomputed lowercase; scan is a tight `includes` loop; measure before launch, paid plan if needed |
| Abuse of a public endpoint | rate limit rule, query length cap, `limit` clamp |
| Cloudflare account lock-in | the worker is ~150 lines of fetch + string work; porting to Deno/Vercel is an hour |
| Wiki text republished under a non-commercial licence | attribution in responses, non-commercial use documented |

## Non-goals

- Replacing the local RAG for offline use.
- Full-text ranking (BM25) in the MVP — Tier B.
- Any write path, accounts, or user state.
- Serving images or infobox data (not in the text edition at all).
