// Local harness: runs the worker's fetch handler in Node against the live site.
// Usage: node test-local.mjs [baseUrl]   (no baseUrl runs the handler directly)
const target = process.argv[2];

globalThis.caches = {
  default: {
    _store: new Map(),
    async match(req) {
      const key = typeof req === "string" ? req : req.url;
      return this._store.get(key) || undefined;
    },
    async put(req, res) {
      const key = typeof req === "string" ? req : req.url;
      this._store.set(key, res);
    },
  },
};

const mod = await import("./src/index.js");
const handler = mod.default;

async function call(path) {
  const url = target ? new URL(path, target) : new URL(path, "http://worker.local");
  const res = await handler.fetch(new Request(url), {});
  const body = await res.text();
  return { status: res.status, body };
}

const checks = [];
checks.push(["health", "/v1/health"]);
checks.push(["search exact", "/v1/search?q=rune%20scimitar&limit=3"]);
checks.push(["search phrase", "/v1/search?q=dragon%20slayer&limit=3"]);
checks.push(["search broad", "/v1/search?q=dragon&limit=2"]);
checks.push(["page", "/v1/page?slug=Rune_scimitar"]);
checks.push(["missing q", "/v1/search"]);
checks.push(["bad slug", "/v1/page?slug=../../etc/passwd"]);
checks.push(["unknown route", "/nope"]);

for (const [label, path] of checks) {
  const t0 = Date.now();
  const { status, body } = await call(path);
  const ms = Date.now() - t0;
  console.log(`\n=== ${label} (${path}) -> ${status} in ${ms} ms`);
  if (path.startsWith("/v1/search?q")) {
    const data = JSON.parse(body);
    console.log(`count=${data.count} took_ms=${data.took_ms}`);
    for (const r of data.results) {
      console.log(`  ${r.title} [${r.slug}] ${r.score}`);
      if (r.snippet) console.log(`    ${r.snippet.slice(0, 120)}`);
    }
  } else if (path === "/v1/page?slug=Rune_scimitar") {
    console.log(body.slice(0, 200).replace(/\s+/g, " "));
    console.log(`... ${body.length} chars`);
  } else {
    console.log(body.slice(0, 200));
  }
}
