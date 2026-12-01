/**
 * One-call search for the offline OSRS wiki archive.
 *
 * Data comes from the published Pages site, so it stays the single source of truth:
 *   GET /data/search.json   -> [[slug, title, title_lower], ...]
 *   GET /wiki/<slug>.html   -> article page
 *
 * Routes
 *   GET /v1/search?q=TEXT&limit=10   JSON results with snippets
 *   GET /v1/page?slug=SLUG           text/plain article body
 *   GET /v1/health                   index stats
 */

const SITE = "https://benzymee.github.io/Offline-OSRS-WIKI-RAG";
const INDEX_URL = `${SITE}/data/search.json`;
const DOCIDS_URL = `${SITE}/data/docids.json`;
const SHARD_URL = ch => `${SITE}/data/idx/${ch}.json`;
const INDEX_TTL = 60 * 60 * 1000;      // in-memory copy
const PAGE_TTL = 60 * 60;              // seconds, Cache API
const MAX_LIMIT = 50;
const MAX_QUERY = 200;
const MAX_PAGE_CHARS = 60000;
const SLUG_RE = /^[A-Za-z0-9_.()+-]{1,200}$/;

let index = { rows: null, at: 0 };
let docIds = { rows: null, at: 0 };
const shards = new Map();

async function getIndex() {
  if (index.rows && Date.now() - index.at < INDEX_TTL) return index.rows;
  const cache = caches.default;
  const key = new Request(INDEX_URL);
  let res = await cache.match(key);
  if (!res) {
    res = await fetch(INDEX_URL, { cf: { cacheTtl: 3600 } });
    if (!res.ok) throw new Error(`index fetch failed: ${res.status}`);
    res = new Response(res.body, res);
    await cache.put(key, res.clone());
  }
  const rows = await res.json();
  index = { rows, at: Date.now() };
  return rows;
}

const STOP = new Set(("a about above after again against all also am an and any are as at be " +
  "because been before being below between both but by can could did do does doing down during " +
  "each few for from further had has have having he her here hers herself him himself his how i " +
  "if in into is it its itself just me more most my myself no nor not now of off on once only or " +
  "other our ours ourselves out over own same she should so some such than that the their theirs " +
  "them themselves then there these they this those through to too under until up very was we " +
  "were what when where which while who whom why will with would you your yours yourself " +
  "yourselves may must might shall one two three however get got give find make").split(" "));

function fold(word) {
  // must match builder/build_body_index.py: bars -> bar, bones -> bone
  if (word.length > 4 && word.endsWith("s") && !word.endsWith("ss")) return word.slice(0, -1);
  return word;
}

function tokenize(text) {
  return text.toLowerCase().split(/[^a-z0-9]+/)
    .filter(t => t.length >= 3 && t.length <= 24 && !STOP.has(t) && !/^[0-9]+$/.test(t))
    .map(fold);
}

async function cachedJson(url, store) {
  const cache = caches.default;
  const key = new Request(url);
  let res = await cache.match(key);
  if (!res) {
    res = await fetch(url, { cf: { cacheTtl: 3600 } });
    if (!res.ok) throw new Error(`${url} -> ${res.status}`);
    res = new Response(res.body, res);
    await cache.put(key, res.clone());
  }
  return res.json();
}

async function getDocIds() {
  if (docIds.rows && Date.now() - docIds.at < INDEX_TTL) return docIds.rows;
  const rows = await cachedJson(DOCIDS_URL, docIds);
  docIds = { rows, at: Date.now() };
  return rows;
}

async function getShard(ch) {
  if (shards.has(ch)) return shards.get(ch);
  let data = {};
  try {
    data = await cachedJson(SHARD_URL(ch));
  } catch {
    data = {};
  }
  shards.set(ch, data);
  return data;
}

async function bodySearch(tokens, limit) {
  if (!tokens.length) return [];
  const [docs, ...loaded] = await Promise.all([
    getDocIds(),
    ...tokens.map(t => getShard(t[0])),
  ]);

  const terms = [];
  tokens.forEach((t, i) => {
    const posting = loaded[i] && loaded[i][t];
    if (posting) terms.push({ t, ids: posting.split(",").map(Number) });
  });
  if (!terms.length) return [];

  // IDF: a term in 20 articles says more than one in 3000
  const weight = n => 1 / Math.log2(2 + n);
  const tally = new Map();
  for (const term of terms) {
    const w = weight(term.ids.length);
    for (const id of term.ids) {
      const entry = tally.get(id);
      if (entry) { entry.matched += 1; entry.score += w; }
      else tally.set(id, { matched: 1, score: w });
    }
  }

  // require every term first, then all-but-one, then whatever shares the rarest term
  const full = terms.length;
  let pool = [...tally.entries()].filter(([, e]) => e.matched === full);
  if (!pool.length) pool = [...tally.entries()].filter(([, e]) => e.matched >= Math.max(1, full - 1));
  if (!pool.length) pool = [...tally.entries()];

  const titleOf = new Map((index.rows || []).map(([slug, , lower]) => [slug, lower]));
  const ranked = pool.map(([id, e]) => {
    const slug = docs[id];
    const titleLower = titleOf.get(slug) || "";
    const titleHits = tokens.filter(t => titleLower.includes(t)).length;
    return { slug, score: e.score + titleHits * 0.6, matched: "body" };
  });

  ranked.sort((a, b) => b.score - a.score || a.slug.length - b.slug.length || a.slug.localeCompare(b.slug));
  return ranked.slice(0, limit).map(r => ({ ...r, score: Math.round(r.score * 100) / 100 }));
}

function score(titleLower, tokens, queryLower) {
  // partial title matches still count: "monkey madness requirements" should reach Monkey Madness
  const matched = tokens.filter(t => titleLower.includes(t)).length;
  if (matched === 0) return 0;
  if (tokens.length >= 2 && matched < 2) return 0;
  let s = matched * 4;
  if (titleLower === queryLower) s += 100;
  else if (titleLower.startsWith(queryLower)) s += 40;
  else if (tokens.every(t => titleLower.split(/[^a-z0-9]+/).includes(t))) s += 20;
  s += Math.max(0, 10 - titleLower.length / 10);
  return s;
}

function search(rows, query, limit) {
  const queryLower = query.toLowerCase().trim();
  const tokens = tokenize(query);
  if (!tokens.length) return [];
  const hits = [];
  for (const [slug, title, lower] of rows) {
    const s = score(lower, tokens, queryLower);
    if (s > 0) hits.push({ slug, title, score: s });
  }
  hits.sort((a, b) => b.score - a.score || a.title.length - b.title.length ||
                      a.title.localeCompare(b.title));
  return hits.slice(0, limit);
}

function htmlToText(html) {
  const body = html.split("<article>")[1] || html;
  return body
    .replace(/<script[\s\S]*?<\/script>/gi, " ")
    .replace(/<style[\s\S]*?<\/style>/gi, " ")
    .replace(/<\/?(p|h[1-6]|li|tr|div|br)[^>]*>/gi, "\n")
    .replace(/<[^>]+>/g, "")
    .replace(/&amp;/g, "&").replace(/&lt;/g, "<").replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"').replace(/&#39;/g, "'")
    .replace(/[ \t]+/g, " ")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}

async function fetchArticle(slug) {
  const cache = caches.default;
  const url = `${SITE}/wiki/${encodeURIComponent(slug)}.html`;
  const key = new Request(url);
  let res = await cache.match(key);
  if (!res) {
    res = await fetch(url, { cf: { cacheTtl: 3600 } });
    if (!res.ok) return null;
    res = new Response(res.body, res);
    await cache.put(key, res.clone());
  }
  return htmlToText(await res.text());
}

function snippet(text, tokens, width = 220) {
  const lower = text.toLowerCase();
  let at = -1;
  for (const t of tokens) {
    const i = lower.indexOf(t);
    if (i >= 0 && (at < 0 || i < at)) at = i;
  }
  if (at < 0) return text.slice(0, width).trim() + " …";
  const start = Math.max(0, at - 90);
  const cut = text.slice(start, start + width).replace(/\s+/g, " ").trim();
  return (start > 0 ? "… " : "") + cut + " …";
}

function json(payload, status = 200) {
  return new Response(JSON.stringify(payload, null, 2), {
    status,
    headers: {
      "content-type": "application/json; charset=utf-8",
      "access-control-allow-origin": "*",
      "cache-control": "public, max-age=300",
    },
  });
}

function error(message, status) {
  return json({ error: message }, status);
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method !== "GET") return error("method not allowed", 405);

    if (env && env.WORKER_TOKEN) {
      const token = request.headers.get("x-api-key") || url.searchParams.get("token");
      if (token !== env.WORKER_TOKEN) return error("unauthorized", 401);
    }

    if (url.pathname === "/v1/health") {
      try {
        const rows = await getIndex();
        return json({
          ok: true,
          articles: rows.length,
          cached_at: new Date(index.at).toISOString(),
          source: SITE,
        });
      } catch (e) {
        return error(String(e.message || e), 503);
      }
    }

    if (url.pathname === "/v1/page") {
      const slug = (url.searchParams.get("slug") || "").trim();
      if (!SLUG_RE.test(slug)) return error("invalid slug", 400);
      const text = await fetchArticle(slug);
      if (text === null) return error("article not found", 404);
      return new Response(text.slice(0, MAX_PAGE_CHARS), {
        headers: {
          "content-type": "text/plain; charset=utf-8",
          "access-control-allow-origin": "*",
          "cache-control": "public, max-age=3600",
        },
      });
    }

    if (url.pathname === "/v1/search") {
      const q = (url.searchParams.get("q") || "").trim();
      if (!q) return error("missing q", 400);
      if (q.length > MAX_QUERY) return error("q too long", 400);
      const limit = Math.min(Math.max(parseInt(url.searchParams.get("limit") || "10", 10) || 10, 1), MAX_LIMIT);

      const started = Date.now();
      let rows;
      try {
        rows = await getIndex();
      } catch (e) {
        return error(String(e.message || e), 503);
      }
      const tokens = tokenize(q);
      const wantSnippets = url.searchParams.get("snippets") !== "0";

      // titles first, then article text as a fallback so "where do I get X" still lands
      const titleCap = url.searchParams.get("titles") === "1" ? limit : Math.min(limit, 3);
      const titleHits = search(rows, q, titleCap).map(h => ({ ...h, matched: "title" }));

      const seen = new Set(titleHits.map(h => h.slug));
      let hits = titleHits;
      if (titleHits.length < limit) {
        try {
          const extra = await bodySearch(tokens, limit - titleHits.length);
          hits = titleHits.concat(extra.filter(h => !seen.has(h.slug)));
        } catch {
          hits = titleHits;
        }
      }

      const titleBySlug = new Map(rows.map(([slug, title]) => [slug, title]));

      // fetch article text in parallel so the reply waits on the slowest, not the sum
      const texts = await Promise.all(hits.map(async hit => {
        if (!wantSnippets) return null;
        try {
          return await fetchArticle(hit.slug);
        } catch {
          return null;
        }
      }));

      const results = hits.map((hit, i) => ({
        title: hit.title || titleBySlug.get(hit.slug) || hit.slug,
        slug: hit.slug,
        url: `${SITE}/wiki/${hit.slug}.html`,
        matched: hit.matched,
        snippet: texts[i] ? snippet(texts[i], tokens) : "",
        score: Math.round((hit.score || 0) * 10) / 10,
      }));

      return json({
        query: q,
        took_ms: Date.now() - started,
        count: results.length,
        results,
        attribution: "Old School RuneScape Wiki, CC BY-NC-SA 3.0",
      });
    }

    return error("unknown route: try /v1/search?q=", 404);
  },
};
