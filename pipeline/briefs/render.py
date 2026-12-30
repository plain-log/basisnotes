#!/usr/bin/env python3
"""Static renderer for the 6-section global event brief + index + sitemap."""
from __future__ import annotations

import argparse
import html
import json
import logging
import sys
import xml.etree.ElementTree as ET
from datetime import date as date_type, datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
SITE = BASE.parent.parent
BRIEFS = SITE / "briefs"
DATA = BRIEFS / "data"
SITE_URL = "https://basisnotes.com"

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
log = logging.getLogger("briefs.render")


def e(v) -> str:
    return html.escape(str(v if v is not None else ""), quote=True)


def tag(text: str) -> str:
    return f'<span class="tag">{e(text)}</span>' if text else ""


def link(url: str, label: str = "信源") -> str:
    if url and (url.startswith("http://") or url.startswith("https://")):
        return f'<a href="{e(url)}" target="_blank" rel="noopener noreferrer">{e(label)}</a>'
    return "—"


def times(item: dict) -> str:
    utc = item.get("published_at_utc") or ""
    bj = item.get("published_at_bj") or ""
    return f'<time class="num">{e(utc)}</time> / <time class="num">{e(bj)} (BJ)</time>'


def item_meta(item: dict) -> str:
    parts = []
    if item.get("published_at_utc") or item.get("published_at_bj"):
        parts.append(times(item))
    if item.get("us_market_session"):
        parts.append(tag(item["us_market_session"]))
    return " · ".join(parts)


def chain_html(val) -> str:
    if isinstance(val, list):
        return " → ".join(e(x) for x in val if x)
    return e(val or "")


def entry(title: str, badges: list[str], meta: str, facts: list[tuple[str, str]], source_url: str) -> str:
    b = " ".join(tag(x) for x in badges if x)
    out = [f'<div class="brief-entry">', f'<p class="entry-head">{e(title)} {b}</p>']
    if meta:
        out.append(f'<p class="entry-meta">{meta}</p>')
    for label, body in facts:
        if body:
            out.append(f'<p class="entry-line"><span class="entry-label">{e(label)}：</span>{body}</p>')
    out.append(f'<p class="entry-line"><span class="entry-label">信源：</span>{link(source_url)}</p>')
    out.append("</div>")
    return "\n".join(out)


def empty_section() -> str:
    return '<p class="empty-note">本日无高冲击更新。</p>'


def render_banks(sec: dict) -> str:
    items = sec.get("items", [])
    if not items:
        return empty_section()
    rows = []
    for it in items:
        rows.append(
            "<tr>"
            f"<td>{e(it.get('institution'))}</td>"
            f"<td>{tag(it.get('stance'))}</td>"
            f"<td>{e(it.get('action'))}</td>"
            f"<td>{e(it.get('current_view'))}</td>"
            f"<td>{e(it.get('key_driver'))}</td>"
            f"<td>{link(it.get('source_url'))}</td>"
            "</tr>"
        )
    note = sec.get("consensus_note") or ""
    tail = f'<p class="consensus"><span class="entry-label">共识与预期差：</span>{e(note)}</p>' if note else ""
    return (
        '<div class="table-wrap"><table><thead><tr>'
        '<th scope="col">机构</th><th scope="col">阵营</th><th scope="col">变动</th>'
        '<th scope="col">最新预测</th><th scope="col">核心逻辑</th><th scope="col">信源</th>'
        '</tr></thead><tbody>' + "".join(rows) + "</tbody></table></div>" + tail
    )


def render_x(items: list[dict]) -> str:
    if not items:
        return empty_section()
    return "\n".join(
        entry(
            it.get("author") or "", [], item_meta(it),
            [("核心事实", e(it.get("summary"))), ("市场关联", e(it.get("market_relevance")))],
            it.get("source_url", ""),
        )
        for it in items
    )


def render_mag7(items: list[dict]) -> str:
    if not items:
        return empty_section()
    return "\n".join(
        entry(
            it.get("title") or "", [it.get("ticker")], item_meta(it),
            [("事实", e(it.get("summary"))), ("传导链", chain_html(it.get("transmission_chain")))],
            it.get("source_url", ""),
        )
        for it in items
    )


def render_fed(sec: dict) -> str:
    releases = sec.get("data_releases", [])
    events = sec.get("events", [])
    if not releases and not events:
        return empty_section()
    out = []
    if releases:
        rows = "".join(
            "<tr>"
            f'<td class="num"><time datetime="{e(r.get("published_at_utc") or "")}">{e(r.get("indicator"))}</time></td>'
            f'<td class="num">{e(r.get("previous"))}</td>'
            f'<td class="num">{e(r.get("forecast"))}</td>'
            f'<td class="num">{e(r.get("actual"))}</td>'
            "</tr>"
            for r in releases
        )
        out.append(
            '<div class="table-wrap"><table><thead><tr>'
            '<th scope="col">指标</th><th scope="col" class="num">前值</th>'
            '<th scope="col" class="num">预期</th><th scope="col" class="num">公布值</th>'
            '</tr></thead><tbody>' + rows + "</tbody></table></div>"
        )
    if events:
        out.append('<div class="brief-subhead">官员表态与纪要</div>')
        out.append("\n".join(
            entry(it.get("title") or "", [], item_meta(it), [("核心事实", e(it.get("summary")))], it.get("source_url", ""))
            for it in events
        ))
    return "\n".join(out)


def render_policy(items: list[dict], tags: bool) -> str:
    if not items:
        return empty_section()
    return "\n".join(
        entry(
            it.get("title") or "",
            ([it.get("tag")] if tags else []) + ([it.get("tag2")] if tags and it.get("tag2") else []),
            item_meta(it),
            [
                ("事实", e(it.get("summary"))),
                ("传导链", chain_html(it.get("transmission_chain"))),
                ("证伪点", e(it.get("falsification_point"))),
            ],
            it.get("source_url", ""),
        )
        for it in items
    )


EXTRA_CSS = """
/* ---- 6-section global event brief ---- */
h1.brief-title { font-size: 1.5rem; line-height: 1.35; margin: 0 0 0.5rem; }
.meta .tag { margin-left: 0.25rem; }
.consensus { margin: 0.7rem 0 0; font-size: 0.9rem; }
.consensus .entry-label, .entry-label { color: var(--muted); font-weight: 600; }
.empty-note { font-size: 0.85rem; color: var(--muted); margin: 0.35rem 0; }
.brief-subhead { font-size: 0.82rem; font-weight: 700; color: var(--muted); letter-spacing: 0.06em; margin: 1rem 0 0.6rem; }
.brief-entry { border-top: 1px solid var(--rule); padding: 0.75rem 0; }
.brief-entry:first-of-type { border-top: none; }
.entry-head { font-weight: 600; margin: 0 0 0.25rem; }
.entry-meta, .entry-line { margin: 0.2rem 0; font-size: 0.9rem; }
.entry-meta { font-size: 0.8rem; color: var(--muted); font-variant-numeric: tabular-nums; }
.audit-note { font-size: 0.76rem; color: var(--muted); line-height: 1.55; }
.audit-note p { margin: 0.25rem 0; }
.mock-banner {
  border: 1px solid var(--accent);
  color: var(--accent);
  font-size: 0.82rem;
  font-weight: 600;
  letter-spacing: 0.06em;
  padding: 0.45rem 0.7rem;
  margin: 0 0 1.2rem;
}
"""


def render_page(data: dict) -> str:
    d = e(data["date"])
    title = f"全球事件流简报：{d}"
    url = f"{SITE_URL}/briefs/{d}.html"
    mode = (data.get("mode") or "").upper()
    is_mock = mode == "MOCK"
    status = "MOCK" if is_mock else data.get("status", "DRAFT")
    window = data.get("coverage_window_utc", "")
    sections = data.get("sections", {})
    stats = data.get("source_stats", {})
    failed = stats.get("failed_sources", [])
    total = stats.get("total_fetched", 0)
    robots = '  <meta name="robots" content="noindex, nofollow">\n' if is_mock else ""
    banner = '      <div class="mock-banner">演示数据 / 非真实事件</div>\n' if is_mock else ""

    ld = {
        "@context": "https://schema.org",
        "@type": "Report",
        "headline": title,
        "datePublished": d,
        "dateModified": d,
        "url": url,
        "inLanguage": ["zh-CN", "en"],
        "publisher": {"@type": "Organization", "name": "BASIS", "url": SITE_URL + "/"},
        "isAccessibleForFree": True,
        "about": "Global macro, policy, semiconductor and AI event flow",
    }
    failed_names = "、".join(f"{x.get('name') or x.get('id')}（{x.get('reason')}）" for x in failed) or "无"
    audit = (
        f'<p>抓取总数：{e(total)} · 失败信源：{e(failed_names)}'
        + (f' · 渲染模式：{e(mode)}' if mode else "")
        + "</p>"
        '<p>本简报仅供研究与数据审计，不构成投资建议。</p>'
    )

    blocks = [
        ("s1", "1. 国际投行", render_banks(sections.get("investment_banks") or {})),
        ("s2", "2. X 头条", render_x(sections.get("x_headlines") or [])),
        ("s3", "3. 美股 7 姐妹大消息", render_mag7(sections.get("mag7") or [])),
        ("s4", "4. 美联储与核心经济数据", render_fed(sections.get("fed_macro") or {})),
        ("s5", "5. 懂王动态", render_policy(sections.get("trump") or [], True)),
        ("s6", "6. 半导体与 AI", render_policy(sections.get("semi_ai") or [], True)),
    ]
    sections_html = "\n\n".join(
        f'<section aria-labelledby="{sid}">\n<h2 id="{sid}">{e(heading)}</h2>\n{body}\n</section>'
        for sid, heading, body in blocks
    )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{title} | BASIS</title>
  <meta name="description" content="BASIS 全球事件流简报 {d}：国际投行、X 头条、美股 7 姐妹、美联储与核心经济数据、政策动态、半导体与 AI 六板块结构化记录。">
  <link rel="canonical" href="{url}">
{robots}  <meta property="og:title" content="{title} | BASIS">
  <meta property="og:description" content="全球事件流简报：6 板块结构化事实、传导链与证伪点。">
  <meta property="og:type" content="article">
  <meta property="og:url" content="{url}">
  <meta property="og:site_name" content="BASIS">
  <link rel="stylesheet" href="../style.css">
  <style>{EXTRA_CSS}</style>
  <script type="application/ld+json">
{json.dumps(ld, ensure_ascii=False, indent=2)}
  </script>
</head>
<body>
  <header>
    <div class="masthead">
      <a class="brand" href="../index.html">BASIS</a>
      <nav class="site-nav" aria-label="Primary">
        <a href="./index.html">Briefs</a>
        <a href="../audits/cninfo-edgar-timestamps.html">Audits</a>
        <a href="../strategies/sample-strategy.html">Strategies</a>
        <a href="../lakehouse/">Lakehouse</a>
      </nav>
    </div>
  </header>

  <main>
    <article>
      <h1 class="brief-title">{title}</h1>
      <p class="meta">
        <span>发布日期 <time datetime="{d}">{d}</time></span>
        <span>栏目 Briefs</span>
        <span>覆盖周期 UTC <span class="mono">{e(window)}</span></span>
        <span>状态 {tag(status)}</span>
      </p>

{banner}{sections_html}

      <section aria-labelledby="s-audit">
        <h2 id="s-audit">采集与审计注记</h2>
        <div class="audit-note">{audit}</div>
      </section>
    </article>
  </main>

  <footer>
    <p class="contact">Contact: <a href="mailto:audit@basisnotes.com">audit@basisnotes.com</a></p>
    <p>本网站仅提供数据口径与研究记录，不构成任何投资建议。</p>
  </footer>
</body>
</html>
"""


def render_index(dates: list[str]) -> str:
    rows = []
    for d in sorted(set(dates), reverse=True):
        dp = DATA / f"{d}.json"
        mode = (json.loads(dp.read_text(encoding="utf-8")).get("mode") or "").upper() if dp.exists() else ""
        badge = "MOCK" if mode == "MOCK" else "DRAFT"
        rows.append(
            "<tr>"
            f'<td class="num"><time datetime="{e(d)}">{e(d)}</time></td>'
            f'<td><a href="./{e(d)}.html">全球事件流简报：{e(d)}</a></td>'
            f'<td>{tag(badge)}</td>'
            "</tr>"
        )
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Briefs — 全球事件流简报 | BASIS</title>
  <meta name="description" content="BASIS 全球事件流简报归档：国际投行、X 头条、美股 7 姐妹、美联储与宏观数据、政策动态、半导体与 AI。">
  <link rel="canonical" href="{SITE_URL}/briefs/index.html">
  <link rel="stylesheet" href="../style.css">
</head>
<body>
  <header>
    <div class="masthead">
      <a class="brand" href="../index.html">BASIS</a>
      <nav class="site-nav" aria-label="Primary">
        <a href="./index.html">Briefs</a>
        <a href="../audits/cninfo-edgar-timestamps.html">Audits</a>
        <a href="../strategies/sample-strategy.html">Strategies</a>
        <a href="../lakehouse/">Lakehouse</a>
      </nav>
    </div>
  </header>

  <main>
    <section aria-labelledby="h-briefs">
      <h2 id="h-briefs">Briefs — 全球事件流简报</h2>
      <div class="table-wrap">
        <table>
          <thead><tr><th scope="col">Date</th><th scope="col">Title</th><th scope="col">Status</th></tr></thead>
          <tbody>
{chr(10).join(rows)}
          </tbody>
        </table>
      </div>
    </section>
  </main>

  <footer>
    <p class="contact">Contact: <a href="mailto:audit@basisnotes.com">audit@basisnotes.com</a></p>
    <p>本网站仅提供数据口径与研究记录，不构成任何投资建议。</p>
  </footer>
</body>
</html>
"""


def update_sitemap(new_urls: list[str], remove_urls: list[str] | None = None) -> None:
    path = SITE / "sitemap.xml"
    if not path.exists():
        return
    ns = "http://www.sitemaps.org/schemas/sitemap/0.9"
    ET.register_namespace("", ns)
    root = ET.parse(path).getroot()
    for u_el in root.findall(f"{{{ns}}}url"):
        loc = u_el.find(f"{{{ns}}}loc")
        if loc is not None and loc.text and loc.text.strip() in (remove_urls or []):
            root.remove(u_el)
    existing = {el.text.strip() for el in root.findall(f"{{{ns}}}url/{{{ns}}}loc") if el.text}
    for u in new_urls:
        if u in existing:
            continue
        url_el = ET.SubElement(root, f"{{{ns}}}url")
        ET.SubElement(url_el, f"{{{ns}}}loc").text = u
        ET.SubElement(url_el, f"{{{ns}}}lastmod").text = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        existing.add(u)
    ET.indent(root, space="  ")
    path.write_text(ET.tostring(root, encoding="unicode") + "\n", encoding="utf-8")


def render(data: dict) -> Path:
    d = data["date"]
    page = BRIEFS / f"{d}.html"
    page.write_text(render_page(data), encoding="utf-8")
    dates = sorted({p.stem for p in DATA.glob("????-??-??.json")} | {p.stem for p in BRIEFS.glob("????-??-??.html")})
    (BRIEFS / "index.html").write_text(render_index(dates), encoding="utf-8")
    if (data.get("mode") or "").upper() == "MOCK":
        update_sitemap([f"{SITE_URL}/briefs/index.html"], remove_urls=[f"{SITE_URL}/briefs/{d}.html"])
    else:
        update_sitemap([f"{SITE_URL}/briefs/{d}.html", f"{SITE_URL}/briefs/index.html"])
    log.info("Rendered %s, briefs/index.html, sitemap.xml", page)
    return page


def main() -> int:
    ap = argparse.ArgumentParser(description="Render 6-section brief HTML")
    ap.add_argument("--date", help="YYYY-MM-DD (default: today)")
    args = ap.parse_args()
    try:
        d = datetime.strptime(args.date, "%Y-%m-%d").date() if args.date else datetime.now(timezone.utc).date()
    except ValueError:
        log.error("--date must be YYYY-MM-DD")
        return 2
    p = DATA / f"{d.isoformat()}.json"
    if not p.exists():
        log.error("Missing structured data: %s", p)
        return 1
    render(json.loads(p.read_text(encoding="utf-8")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
