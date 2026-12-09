# Wiki search worker

A ~150-line Cloudflare Worker that answers wiki questions in one call. It reads the published
Pages site, so nothing needs rebuilding when the wiki updates — the site stays the source of truth.

> **The live endpoint is https://benzymescripts.xyz/v1**, the self-hosted copy of this worker on
> server1 (see [`deploy/server1/`](../deploy/server1/README.md)). This Worker still answers on
> `osrs-wiki.benzymeshcwge.site`, but it is a secondary deployment kept for reference.

Live (secondary): **https://osrs-wiki.benzymeshcwge.site**

Design rationale, options considered, costs and risks: [SCOPE.md](SCOPE.md).

## Routes

```text
GET /v1/search?q=rune scimitar&limit=5   JSON: title, slug, url, snippet, score, matched
GET /v1/page?slug=Rune_scimitar          text/plain article body
GET /v1/health                           article count and cache age
```

```powershell
curl "https://osrs-wiki.benzymeshcwge.site/v1/search?q=runite%20bars"
```

`/v1/search` answers from titles first and then from article text, so natural questions work:

| Query | Top answer |
|---|---|
| `where do I get runite bars` | Money making guide ? **Runite bar** |
| `best food for bossing` | **Food/Fast foods** |
| `monkey madness requirements` | **Monkey Madness I** |

Options: `limit` 1?50, `snippets=0` to skip article fetches, `titles=1` to search names only.

## Deploy

```powershell
cd worker
npm install          # brings in wrangler from package.json
npx wrangler login   # opens the browser once
npm run deploy       # deploys to the custom domain in wrangler.toml
```

`npm run dev` serves locally on `:8787`, `npm test` runs the harness against the live data,
`npm run tail` streams production logs.

`wrangler.toml` pins the custom domain (`osrs-wiki.benzymeshcwge.site`). Because a custom domain
route is set, the `workers.dev` hostname stays disabled, so the Cloudflare account subdomain is
never exposed. Point `openapi.json` (`servers[0].url`) at the domain you use.

First deploy is free tier: 100k requests/day, 10 ms CPU per request. The index is a single
2.3 MB fetch (~600 KB gzipped) per cold isolate, then kept in memory.

## Test

```powershell
curl "https://osrs-wiki.benzymeshcwge.site/v1/search?q=rune%20scimitar"
curl "https://osrs-wiki.benzymeshcwge.site/v1/page?slug=Rune_scimitar"
curl "https://osrs-wiki.benzymeshcwge.site/v1/health"
```

Locally, without deploying:

```powershell
node test-local.mjs http://localhost:8787   # after `wrangler dev`
```

## Wiring a cloud agent

**ChatGPT**: create a custom GPT → Configure → Actions → import `openapi.json`, set the server
URL, and it can call `searchWiki` and `readWikiPage`.

**Claude / MCP clients**: wrap the two routes in a tiny MCP server, or use any HTTP-tool bridge
pointed at the same OpenAPI schema.

## Optional token

Set `WORKER_TOKEN` in `wrangler.toml` to require `?token=` or an `x-api-key` header. Leave it
unset for a public endpoint.
