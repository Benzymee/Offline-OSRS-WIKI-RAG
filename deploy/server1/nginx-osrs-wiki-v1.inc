# OSRS wiki search API: self-hosted port of the Offline-OSRS-WIKI-RAG worker.
# Archive data lives in /opt/osrs-wiki/docs and is served by
# osrs-wiki-api.service on 127.0.0.1:8799. Public, read-only, GET only.
location ^~ /v1/ {
    proxy_pass http://127.0.0.1:8799;
    proxy_http_version 1.1;
    proxy_set_header Connection "";
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_read_timeout 30s;
    limit_except GET { deny all; }
    add_header Cache-Control "public, max-age=300" always;
    include /etc/nginx/snippets/ge-security-headers.inc;
}
