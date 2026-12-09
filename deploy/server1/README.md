# Hosting the API on server1 (benzymescripts.xyz)

The archive and the search API also run self-hosted on the VPS that serves
`https://benzymescripts.xyz`, so agents can use the same `/v1` endpoints without
depending on the Cloudflare worker.

| Piece | Where |
| --- | --- |
| Archive (this repo's `docs/`) | `/opt/osrs-wiki/docs` (sparse checkout, read-only) |
| Service | `/opt/osrs-wiki-api/osrs_wiki_api.py`, systemd unit `osrs-wiki-api` |
| Listen address | `127.0.0.1:8799` (not exposed directly) |
| Public paths | `https://benzymescripts.xyz/v1/{health,search,page}` |
| Nginx | `/etc/nginx/snippets/osrs-wiki-v1.inc`, included by the site's server block |

`osrs_wiki_api.py` is a stdlib-only Python port of `worker/src/index.js`: same
routes, same params (`q`, `limit`, `snippets=0`, `titles=1`), same scoring,
same response shape, so local and hosted answers match result for result.

## Install

```bash
# 1. archive (sparse: only docs/ is needed)
git clone --depth 1 --filter=blob:none --sparse \
  https://github.com/Benzymee/Offline-OSRS-WIKI-RAG.git /opt/osrs-wiki
cd /opt/osrs-wiki && git sparse-checkout set docs

# 2. service
mkdir -p /opt/osrs-wiki-api
install -m 0644 deploy/server1/osrs_wiki_api.py /opt/osrs-wiki-api/osrs_wiki_api.py
install -m 0644 deploy/server1/osrs-wiki-api.service /etc/systemd/system/osrs-wiki-api.service
systemctl daemon-reload && systemctl enable --now osrs-wiki-api

# 3. nginx
install -m 0644 deploy/server1/nginx-osrs-wiki-v1.inc /etc/nginx/snippets/osrs-wiki-v1.inc
# add once, inside the server block that serves benzymescripts.xyz:
#     include /etc/nginx/snippets/osrs-wiki-v1.inc;
nginx -t && systemctl reload nginx
```

## Verify

```bash
curl -s https://benzymescripts.xyz/v1/health
curl -s 'https://benzymescripts.xyz/v1/search?q=monkey+madness+requirements&limit=3'
curl -s 'https://benzymescripts.xyz/v1/page?slug=Runite_bar' | head -5
systemctl status osrs-wiki-api --no-pager
```

`/v1/health` reports the article count and the moment the index was loaded;
`MemoryCurrent` for the service settles around 30 MB.

## Refresh the archive

`osrs-wiki-refresh.timer` pulls daily at 05:30 and restarts the service only when
the archive changed:

```bash
install -m 0644 deploy/server1/osrs-wiki-refresh.sh /opt/osrs-wiki-api/osrs-wiki-refresh.sh
chmod 755 /opt/osrs-wiki-api/osrs-wiki-refresh.sh
install -m 0644 deploy/server1/osrs-wiki-refresh.service deploy/server1/osrs-wiki-refresh.timer /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now osrs-wiki-refresh.timer
```

Manual refresh:

```bash
cd /opt/osrs-wiki && git pull
systemctl restart osrs-wiki-api   # reloads the index on first request
```

The service re-reads `data/*.json` after an hour on its own, but a restart is
immediate and costs nothing.

## Notes

- `ReadOnlyPaths=/opt/osrs-wiki` and `DynamicUser=yes` in the unit keep the
  service from writing anything into the archive.
- Search needs `data/search.json`, `data/docids.json` and `data/idx/<letter>.json`;
  `/v1/page` needs `wiki/<slug>.html`. A missing letter shard degrades to
  title-only search instead of failing.
- Slugs are checked against `^[A-Za-z0-9_.()+-]{1,200}$`, so `?slug=../etc/passwd`
  is a 400 before any file is opened.
- Article links in results point at the published site
  (`WIKI_SITE_URL`, default the GitHub Pages build), since `/wiki/` is not
  published under this domain.
