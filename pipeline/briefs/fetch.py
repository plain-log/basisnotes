#!/usr/bin/env python3
"""Fetch enabled RSS sources, normalise cross-market timestamps, dump raw JSON."""
from __future__ import annotations

import argparse
import email.utils
import json
import logging
import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import date as date_type, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parent
ET_TZ = ZoneInfo("America/New_York")
BJ_TZ = ZoneInfo("Asia/Shanghai")
UTC = timezone.utc

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
log = logging.getLogger("briefs.fetch")

try:
    import requests
except ImportError:  # pragma: no cover
    requests = None
    import urllib.request

try:
    import feedparser
except ImportError:
    feedparser = None
try:
    import yaml
except ImportError:
    yaml = None


def load_yaml_config() -> dict:
    if yaml is not None:
        return yaml.safe_load((BASE / "sources.yaml").read_text(encoding="utf-8"))
    # Deterministic small YAML subset parser (no third-party dependency required).
    cfg: dict = {"settings": {}, "sources": {}, "entity_aliases": {}}
    top = None
    group = None
    item = None
    alias = None
    for raw in (BASE / "sources.yaml").read_text(encoding="utf-8").splitlines():
        line = raw.split("#")[0].rstrip()
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        s = line.strip()
        if indent == 0 and s.endswith(":"):
            top = s[:-1]
            cfg.setdefault(top, {})
            group = alias = item = None
            continue
        if top == "settings" and indent == 2 and ":" in s:
            k, _, v = s.partition(":")
            v = v.strip().strip('"').strip("'")
            cfg["settings"][k] = int(v) if v.isdigit() else v
        elif top == "sources":
            if indent == 2 and s.endswith(":"):
                group = s[:-1]
                cfg["sources"].setdefault(group, [])
                item = None
            elif indent == 4 and s.startswith("- id:"):
                item = {"id": s[5:].strip().strip('"').strip("'")}
                cfg["sources"].setdefault(group, []).append(item)
            elif indent == 6 and item is not None and ":" in s:
                k, _, v = s.partition(":")
                item[k.strip()] = v.strip().strip('"').strip("'")
        elif top == "entity_aliases":
            if indent == 2 and s.endswith(":"):
                alias = s[:-1].strip('"').strip("'")
                cfg["entity_aliases"][alias] = []
            elif indent == 4 and alias:
                val = s.lstrip("- ").strip().strip('"').strip("'")
                if val:
                    cfg["entity_aliases"][alias].append(val)
    return cfg


def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    s = value.strip()
    if not s:
        return None
    # ISO 8601 incl. trailing Z
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(s)
        return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)
    except (TypeError, ValueError, IndexError):
        pass
    for fmt in ("%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    return None


def market_session(dt_utc: datetime | None) -> str:
    if dt_utc is None:
        return "休市"
    et = dt_utc.astimezone(ET_TZ)
    if et.weekday() >= 5:
        return "休市"
    hm = et.hour * 60 + et.minute
    if 4 * 60 <= hm < 9 * 60 + 30:
        return "盘前"
    if 9 * 60 + 30 <= hm < 16 * 60:
        return "盘中"
    if 16 * 60 <= hm < 20 * 60:
        return "盘后"
    return "休市"


def normalise(dt_utc: datetime | None, inferred: bool = False) -> dict:
    return {
        "published_at_utc": dt_utc.astimezone(UTC).isoformat().replace("+00:00", "Z") if dt_utc else None,
        "published_at_et": dt_utc.astimezone(ET_TZ).isoformat() if dt_utc else None,
        "published_at_bj": dt_utc.astimezone(BJ_TZ).strftime("%Y-%m-%d %H:%M") if dt_utc else None,
        "us_market_session": market_session(dt_utc),
        "timestamp_inferred": inferred,
    }


def strip_html(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text or "")).strip()


def http_get(url: str, timeout: int, user_agent: str) -> bytes:
    headers = {"User-Agent": user_agent, "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*"}
    for attempt, delay in enumerate((0, 2, 5)):
        if delay:
            time.sleep(delay)
        try:
            if requests is not None:
                r = requests.get(url, headers=headers, timeout=timeout)
                if r.status_code == 429 and attempt < 2:
                    continue
                r.raise_for_status()
                return r.content
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except Exception as exc:  # noqa: BLE001
            if getattr(exc, "code", None) == 429 and attempt < 2:
                continue
            raise


def parse_feed(content: bytes, source: dict, now_utc: datetime) -> list[dict]:
    entries: list[dict] = []
    if feedparser is not None:
        parsed = feedparser.parse(content)
        if getattr(parsed, "bozo", False) and not getattr(parsed, "entries", None):
            raise ValueError(f"feedparser: {getattr(parsed, 'bozo_exception', 'parse error')}")
        raw_entries = parsed.entries
        for e in raw_entries:
            link = e.get("link") or ""
            summary = strip_html(e.get("summary") or e.get("description") or "")
            published = e.get("published") or e.get("updated") or e.get("pubDate")
            entries.append({
                "source_id": source["id"],
                "source_name": source["name"],
                "section": source["_section"],
                "title": strip_html(e.get("title") or ""),
                "summary": summary[:800],
                "link": link,
                "published_raw": published,
            })
    else:
        root = ET.fromstring(content)
        tag = root.tag.rsplit("}", 1)[-1]
        items = root.findall(".//item") if tag == "rss" else root.findall("{http://www.w3.org/2005/Atom}entry")
        if not items:
            items = root.findall(".//entry")
        for node in items:
            def child(*names):
                for n in names:
                    el = node.find(n)
                    if el is None:
                        el = node.find("{http://www.w3.org/2005/Atom}" + n)
                    if el is None:
                        for c in node:
                            if c.tag.rsplit("}", 1)[-1] == n:
                                el = c
                                break
                    if el is not None:
                        return el.text or el.attrib.get("href", "")
                return ""
            link = child("link").strip()
            if not link:
                for c in node:
                    if c.tag.rsplit("}", 1)[-1] == "link":
                        link = c.attrib.get("href", "")
                        break
            entries.append({
                "source_id": source["id"],
                "source_name": source["name"],
                "section": source["_section"],
                "title": strip_html(child("title")),
                "summary": strip_html(child("description", "summary"))[:800],
                "link": link,
                "published_raw": child("pubDate", "published", "updated"),
            })
    return entries


def fetch_all(target_date: date_type) -> dict:
    cfg = load_yaml_config()
    settings = cfg["settings"]
    timeout = int(settings.get("request_timeout", 15))
    lookback = int(settings.get("lookback_hours", 24))
    ua = settings.get("user_agent", "BasisNotesBot/1.0 (+https://basisnotes.com)")
    now = datetime.now(UTC)
    end = datetime(target_date.year, target_date.month, target_date.day, 23, 59, 59, tzinfo=UTC) if target_date != now.date() else now
    start = end - timedelta(hours=lookback)

    items: list[dict] = []
    failed: list[dict] = []
    ok_sources: list[dict] = []
    for section, sources in cfg["sources"].items():
        for src in sources:
            if not src.get("enabled", False):
                continue
            s = dict(src, _section=section)
            sid, sname = s["id"], s["name"]
            time.sleep(0.6)  # throttle Google News queries to avoid 429
            try:
                content = http_get(s["url"], timeout, ua)
                entries = parse_feed(content, s, now)
                kept = 0
                for e in entries:
                    dt = parse_dt(e.get("published_raw"))
                    inferred = False
                    if dt is None:
                        dt = now
                        inferred = True
                    if not (start <= dt <= end + timedelta(minutes=5)):
                        continue
                    e.update(normalise(dt, inferred))
                    e.pop("published_raw", None)
                    items.append(e)
                    kept += 1
                ok_sources.append({"id": sid, "name": sname, "section": section, "fetched": len(entries), "in_window": kept})
                log.info("OK   %-20s entries=%d in_window=%d", sid, len(entries), kept)
            except Exception as exc:  # noqa: BLE001 - per-source fault isolation is mandatory
                reason = f"{type(exc).__name__}: {str(exc)[:180]}"
                failed.append({"id": sid, "name": sname, "section": section, "reason": reason})
                log.warning("FAIL %-20s %s", sid, reason)

    items.sort(key=lambda x: x["published_at_utc"] or "", reverse=True)
    result = {
        "date": target_date.isoformat(),
        "coverage_window_utc": f"{start.isoformat().replace('+00:00','Z')} / {end.isoformat().replace('+00:00','Z')}",
        "fetched_at_utc": now.isoformat().replace("+00:00", "Z"),
        "source_stats": {
            "total_fetched": len(items),
            "ok_sources": ok_sources,
            "failed_sources": failed,
        },
        "entity_aliases": cfg["entity_aliases"],
        "items": items,
    }
    out = BASE / "raw" / f"{target_date.isoformat()}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    log.info("Wrote %s (%d items, %d ok, %d failed)", out, len(items), len(ok_sources), len(failed))
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description="Fetch RSS sources for the daily global event brief")
    ap.add_argument("--date", help="YYYY-MM-DD (default: today)")
    args = ap.parse_args()
    try:
        d = datetime.strptime(args.date, "%Y-%m-%d").date() if args.date else datetime.now(UTC).date()
    except ValueError:
        log.error("--date must be YYYY-MM-DD")
        return 2
    fetch_all(d)
    return 0


if __name__ == "__main__":
    sys.exit(main())
