#!/usr/bin/env python3
"""Build a static, machine-readable site from the offline OSRS wiki database.

    python build_wiki.py --db /path/to/osrs_wiki.db --out ../docs

Writes one complete HTML page per article under `docs/wiki/`, an index with search,
and machine files (`data/index.json`, `llms.txt`, `sitemap.xml`, `robots.txt`), so a
browser, a crawler and a cloud AI agent all read the same content.

The source text is wikitext; this strips templates and tables to readable text rather
than pretending to be a full MediaWiki renderer.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
from pathlib import Path

HEADER = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} - OSRS wiki archive</title>
<meta name="description" content="{desc}">
<link rel="stylesheet" href="../assets/style.css">
</head>
<body>
<header class="site">
  <a class="brand" href="../index.html">OSRS wiki archive</a>
  <div class="sub">offline copy, text edition</div>
</header>
<main>
<article>
<h1>{title}</h1>
{body}
</article>
<footer>
  Content from the <a href="https://oldschool.runescape.wiki">Old School RuneScape Wiki</a>,
  CC BY-NC-SA 3.0. <a href="../llms.txt">llms.txt</a>
</footer>
</main>
</body>
</html>
"""

STYLE = """\
:root{--bg:#15171a;--panel:#1d2024;--line:#2b3036;--text:#e6e6e6;--dim:#9aa3ad;--accent:#c8a24a}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:16px/1.6 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline}
header.site{border-bottom:1px solid var(--line);padding:12px 20px}
header.site .brand{font-weight:600;color:var(--text)}
header.site .sub{color:var(--dim);font-size:12.5px}
main{max-width:780px;margin:0 auto;padding:24px 20px 60px}
h1{margin:0 0 12px;font-size:26px;line-height:1.25}
h2{font-size:17px;margin:26px 0 8px;padding-bottom:4px;border-bottom:1px solid var(--line)}
h3{font-size:15px;margin:18px 0 6px;color:var(--dim);text-transform:uppercase;letter-spacing:.4px}
p{margin:10px 0}
ul,ol{margin:10px 0;padding-left:22px}
li{margin:3px 0}
table{border-collapse:collapse;width:100%;font-size:14px;margin:12px 0}
th,td{padding:5px 8px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
th{color:var(--dim);font-size:12px;text-transform:uppercase;letter-spacing:.4px}
footer{border-top:1px solid var(--line);margin-top:36px;padding-top:12px;color:var(--dim);font-size:12px}
#q{width:100%;padding:10px 12px;border-radius:8px;border:1px solid var(--line);background:#101214;color:var(--text);font-size:15px}
#q:focus{outline:1px solid var(--accent);border-color:var(--accent)}
#hits{margin-top:14px;max-height:60vh;overflow:auto}
.hit{display:block;padding:6px 8px;border-radius:6px}
.hit:hover{background:var(--panel)}
.dim{color:var(--dim)}
"""

SEARCH_JS = """\
(function () {
  const q = document.getElementById('q'), hits = document.getElementById('hits');
  if (!q) return;
  let index = null, loading = null;
  function load() {
    if (index) return Promise.resolve(index);
    if (!loading) loading = fetch('/data/index.json').then(r => r.json()).then(rows => index = rows).catch(() => index = []);
    return loading;
  }
  q.addEventListener('input', () => {
    const text = q.value.trim().toLowerCase();
    if (!text) { hits.innerHTML = ''; return; }
    load().then(rows => {
      const out = [];
      for (const r of rows) {
        if (r[1].toLowerCase().includes(text) || r[0].includes(text)) { out.push(r); if (out.length >= 80) break; }
      }
      hits.innerHTML = out.length ? out.map(r =>
        '<a class="hit" href="/wiki/' + r[0] + '.html">' + r[1].replace(/[&<>]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;'}[c])) + '</a>'
      ).join('') : '<p class="dim">No matches.</p>';
    });
  });
})();
"""

# ---------------------------------------------------------------------------
# wikitext -> readable html
# ---------------------------------------------------------------------------

RE_COMMENT = re.compile(r"<!--.*?-->", re.S)
RE_REF = re.compile(r"<ref[^>/]*/>|<ref[^>]*>.*?</ref>", re.S | re.I)
RE_TAG = re.compile(r"</?(?:div|span|center|br|p|small|big|font|gallery|references)[^>]*>", re.I)
RE_HEADING = re.compile(r"^\s*(={2,6})\s*(.+?)\s*\1\s*$")
RE_MEDIA = re.compile(r"\[\[(?:File|Image|Media):[^\]]*\]\]", re.I)
RE_TABLE = re.compile(r"\{\|.*?^\|\}", re.S | re.M)
RE_STYLE_TABLE = re.compile(r"\{\|.*?^\|\}", re.S | re.M)
RE_LINK = re.compile(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]")
RE_EXTLINK = re.compile(r"\[(?:https?://|//)([^\s\]]+)\s+([^\]]+)\]")
RE_URL = re.compile(r"\[(?:https?://|//)([^\s\]]+)\]")
RE_TEMPLATE = re.compile(r"\{\{[^{}]*\}\}")
RE_BOLD = re.compile(r"'{5}(.+?)'{5}|'''(.+?)'''", re.S)
RE_ITALIC = re.compile(r"''(.+?)''", re.S)
RE_QUOTE = re.compile(r"^&gt;\s?(.*)$", re.M)
RE_LINE = re.compile(r"^(?:[*#:;]+\s?)(.*)$", re.M)


def replace_template(m: re.Match) -> str:
    """Keep the text of simple link-like templates, drop everything else.

    {{RSL|RuneScape}} becomes "RuneScape"; an infobox with named parameters is removed.
    """
    inner = m.group(0)[2:-2]
    if "=" in inner or len(inner) > 80:
        return ""
    parts = [p.strip() for p in inner.split("|")]
    if len(parts) <= 2 and parts[-1]:
        return parts[-1]
    return ""


def strip_templates(text: str) -> str:
    """Collapse {{...}} including nesting, innermost first."""
    previous = None
    while previous != text:
        previous = text
        text = RE_TEMPLATE.sub(replace_template, text)
    return text


def clean_text(text: str) -> str:
    text = RE_COMMENT.sub("", text)
    text = RE_REF.sub("", text)
    text = strip_templates(text)
    text = RE_MEDIA.sub("", text)
    text = RE_TAG.sub("", text)
    text = text.replace("''", "")
    text = re.sub(r"\(\s*\)", "", text)
    return text


def inline(text: str, links: dict[str, str]) -> str:
    """Escape once, then convert wiki markup without re-escaping generated html."""
    text = escape(text)

    def wiki_link(m: re.Match) -> str:
        target = m.group(1).strip()
        label = (m.group(2) or target).strip()
        label = label.split("#")[0] or target
        slug = links.get(target.replace("_", " ").lower())
        if slug:
            return f'<a href="../wiki/{slug}.html">{label}</a>'
        return label

    text = RE_LINK.sub(wiki_link, text)
    text = RE_EXTLINK.sub(lambda m: m.group(2), text)
    text = RE_URL.sub(lambda m: f'<span class="dim">{m.group(1)}</span>', text)
    text = RE_BOLD.sub(lambda m: f"<strong>{(m.group(1) or m.group(2) or '').strip()}</strong>", text)
    text = RE_ITALIC.sub(lambda m: f"<em>{m.group(1).strip()}</em>", text)
    return text


def escape(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def cell_text(cell: str) -> str:
    """Drop attribute parts such as `style="..." |` from a wiki table cell."""
    if "|" in cell:
        head, _, tail = cell.rpartition("|")
        if "=" in head or head.strip() in {"", "align", "left", "right", "center"}:
            cell = tail
    return cell.strip()


def render_table(lines: list[str], links: dict[str, str]) -> str:
    rows: list[tuple[bool, list[str]]] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith(("{|", "|}")):
            continue
        if stripped.startswith("|-"):
            continue
        if stripped.startswith("!"):
            cells = [cell_text(c) for c in stripped.lstrip("!").split("!!")]
            rows.append((True, cells))
        elif stripped.startswith("|"):
            cells = [cell_text(c) for c in stripped.lstrip("|").split("||")]
            rows.append((False, cells))
    if not rows:
        return ""
    out = ['<table>']
    for header, cells in rows:
        tag = "th" if header else "td"
        out.append("<tr>" + "".join(f"<{tag}>{inline(c, links)}</{tag}>" for c in cells if c) + "</tr>")
    out.append("</table>")
    return "".join(out)


def to_html(raw: str, links: dict[str, str]) -> str:
    text = clean_text(raw)
    out: list[str] = []
    paragraph: list[str] = []
    list_kind = ""
    lines = text.splitlines()
    i = 0

    def flush_paragraph() -> None:
        if paragraph:
            out.append("<p>" + inline(" ".join(paragraph).strip(), links) + "</p>")
            paragraph.clear()

    def close_list() -> None:
        nonlocal list_kind
        if list_kind:
            out.append(f"</{list_kind}>")
            list_kind = ""

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        i += 1

        if stripped.startswith("{|"):
            block = []
            while i < len(lines) and not lines[i].strip().startswith("|}"):
                block.append(lines[i])
                i += 1
            i += 1
            flush_paragraph()
            close_list()
            table_html = render_table(block, links)
            if table_html:
                out.append(table_html)
            continue

        heading = RE_HEADING.match(stripped)
        if heading:
            flush_paragraph()
            close_list()
            level = min(len(heading.group(1)), 4)
            out.append(f"<h{level}>{inline(heading.group(2), links)}</h{level}>")
            continue

        if not stripped:
            flush_paragraph()
            close_list()
            continue

        if stripped.startswith(("*", "#")):
            flush_paragraph()
            kind = "ul" if stripped[0] == "*" else "ol"
            if kind != list_kind:
                close_list()
                out.append(f"<{kind}>")
                list_kind = kind
            content = stripped.lstrip("*#").strip()
            if content:
                out.append(f"<li>{inline(content, links)}</li>")
            continue

        close_list()
        paragraph.append(stripped)

    flush_paragraph()
    close_list()

    html = "\n".join(out)
    html = re.sub(r"<p>\s*</p>", "", html)
    return html or '<p class="dim">No readable text on this page.</p>'


# ---------------------------------------------------------------------------
# build
# ---------------------------------------------------------------------------

def slugify(title: str) -> str:
    slug = title.replace(" ", "_")
    slug = re.sub(r"[^A-Za-z0-9_.\-()+@]", "", slug)
    slug = re.sub(r"_{2,}", "_", slug).strip("_")
    return slug or "page"


def build(db_path: Path, out: Path, limit: int | None = None) -> None:
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    rows = con.execute("SELECT title, text FROM pages WHERE text IS NOT NULL AND text != ''").fetchall()
    con.close()
    if limit:
        rows = rows[:limit]

    slugs: dict[str, str] = {}
    used: set[str] = set()
    for title, _ in rows:
        base = slugify(title)
        slug = base
        n = 2
        while slug.lower() in used:
            slug = f"{base} ({n})"
            n += 1
        used.add(slug.lower())
        slugs[title.lower()] = slug

    (out / "wiki").mkdir(parents=True, exist_ok=True)
    (out / "data").mkdir(parents=True, exist_ok=True)
    (out / "assets").mkdir(parents=True, exist_ok=True)
    (out / "assets" / "style.css").write_text(STYLE, encoding="utf-8")
    (out / "assets" / "search.js").write_text(SEARCH_JS, encoding="utf-8")

    index: list[list[str]] = []
    written = 0
    for title, text in rows:
        slug = slugs[title.lower()]
        body = to_html(text, slugs)
        desc = re.sub(r"<[^>]+>", " ", body)
        desc = re.sub(r"\s+", " ", desc).strip()[:180]
        page = HEADER.format(title=escape(title), body=body, desc=escape(desc))
        (out / "wiki" / f"{slug}.html").write_text(page, encoding="utf-8")
        index.append([slug, title])
        written += 1

    (out / "data" / "index.json").write_text(
        json.dumps(index, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    landing = HEADER.format(title="OSRS wiki archive", body=(
        f"<p>Offline text edition of the Old School RuneScape wiki: {written:,} articles, "
        "rendered as plain readable HTML.</p>"
        '<input id="q" type="search" placeholder="Search article titles" autocomplete="off">'
        '<div id="hits"></div>'
        "<h2>For machines</h2>"
        '<p><a href="data/index.json">data/index.json</a> lists every article as '
        "<code>[slug, title]</code>; each article lives at <code>wiki/&lt;slug&gt;.html</code>. "
        '<a href="llms.txt">llms.txt</a> explains the layout.</p>').replace(
            '<link rel="stylesheet" href="../assets/style.css">',
            '<link rel="stylesheet" href="assets/style.css">').replace(
            '<a class="brand" href="../index.html">', '<a class="brand" href="index.html">').replace(
            '<a href="../llms.txt">llms.txt</a>', '<a href="llms.txt">llms.txt</a>'),
        desc="Offline text edition of the Old School RuneScape wiki.")
    landing = landing.replace("</body>", '<script src="assets/search.js"></script>\n</body>')
    (out / "index.html").write_text(landing, encoding="utf-8")

    llms = f"""# OSRS wiki archive

> Offline text edition of the Old School RuneScape wiki: {written:,} articles as plain HTML.

## How to use this without a local model

1. Fetch `data/index.json` once. It is a JSON array of `[slug, title]` pairs.
2. Choose the articles the question needs by title.
3. Fetch `wiki/<slug>.html` for those articles; the text is in the document, no JavaScript.

## Layout

- `index.html`: search landing page.
- `wiki/<slug>.html`: one article per page, `<h1>` is the title, headings and lists preserved.
- `data/index.json`: every article title and slug.
- `sitemap.xml`: every page.
- `llms.txt`: this file.

## About the text

- Source is the wiki's wikitext, cleaned to readable text: templates, references and
  tables are removed, internal links flattened, headings and lists kept.
- Item stats that live in infoboxes are therefore missing from these pages; use the
  2004scape archive for server-accurate numbers on the 2004 era.
- Wiki text is CC BY-NC-SA 3.0, from the Old School RuneScape Wiki. Non-commercial use,
  attribution required.
"""
    (out / "llms.txt").write_text(llms, encoding="utf-8")

    base = "https://benzymee.github.io/Offline-OSRS-WIKI-RAG"
    (out / "robots.txt").write_text(
        f"User-agent: *\nAllow: /\nSitemap: {base}/sitemap.xml\n", encoding="utf-8")

    pages = sorted(p.relative_to(out).as_posix() for p in out.rglob("*.html"))
    urls = "".join(f"<url><loc>{base}/{p}</loc></url>\n" for p in pages)
    (out / "sitemap.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + urls + "</urlset>\n", encoding="utf-8")

    total = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    print(f"{written:,} articles, {total / 1048576:.0f} MB in {out}")


def main() -> int:
    ap = argparse.ArgumentParser(description="Build the offline OSRS wiki site")
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=Path("docs"))
    ap.add_argument("--limit", type=int, default=None, help="only the first N pages (testing)")
    args = ap.parse_args()
    if args.out.exists():
        for old in args.out.rglob("*.html"):
            old.unlink()
    args.out.mkdir(parents=True, exist_ok=True)
    build(args.db, args.out, args.limit)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
