#!/usr/bin/env python3
"""LLM denoise / dedupe / entity-normalise into the fixed 6-section brief schema."""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
from datetime import date as date_type, datetime, timezone
from pathlib import Path

from fetch import load_yaml_config, market_session, normalise, parse_dt

BASE = Path(__file__).resolve().parent
SITE = BASE.parent.parent
OUT_DIR = SITE / "briefs" / "data"
SECTIONS = ("investment_banks", "x_headlines", "mag7", "fed_macro", "trump", "semi_ai")
# Highest priority first: an event belongs to exactly one primary section.
DEDUP_PRIORITY = ("trump", "semi_ai", "fed_macro", "mag7", "investment_banks", "x_headlines")

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
log = logging.getLogger("briefs.synthesize")


def load_env() -> dict:
    env = {}
    dotenv = BASE / ".env"
    if dotenv.exists():
        for line in dotenv.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            env[k.strip()] = v.strip().strip('"').strip("'")
    for k in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    env.setdefault("LLM_BASE_URL", "https://api.openai.com/v1")
    env.setdefault("LLM_MODEL", "gpt-4o-mini")
    return env


def blank_sections() -> dict:
    return {
        "investment_banks": {"consensus_note": "", "items": []},
        "x_headlines": [],
        "mag7": [],
        "fed_macro": {"data_releases": [], "events": []},
        "trump": [],
        "semi_ai": [],
    }


def normalise_institution(name: str, aliases: dict) -> str:
    if not name:
        return ""
    low = name.strip().lower()
    for canonical, alts in aliases.items():
        pool = [canonical, *alts]
        if any(low == a.lower() or (len(a) >= 4 and a.lower() in low) for a in pool):
            return canonical
    return name.strip()


def collect_items(section_obj) -> list[dict]:
    if isinstance(section_obj, list):
        return [x for x in section_obj if isinstance(x, dict)]
    if isinstance(section_obj, dict):
        out = []
        for v in section_obj.values():
            if isinstance(v, list):
                out.extend(x for x in v if isinstance(x, dict))
        return out
    return []


def cross_section_dedupe(sections: dict) -> None:
    """Keep each source_url / near-identical headline in at most one primary section."""
    seen_urls: set[str] = set()
    seen_titles: set[str] = set()
    for sec in DEDUP_PRIORITY:
        obj = sections.get(sec)
        if isinstance(obj, list):
            kept = []
            for it in obj:
                url = (it.get("source_url") or "").strip()
                title = re.sub(r"\W+", "", (it.get("title") or it.get("summary") or "").lower())[:80]
                if (url and url in seen_urls) or (title and title in seen_titles):
                    continue
                if url:
                    seen_urls.add(url)
                if title:
                    seen_titles.add(title)
                kept.append(it)
            sections[sec] = kept
        elif isinstance(obj, dict):
            for key, val in obj.items():
                if not isinstance(val, list):
                    continue
                kept = []
                for it in val:
                    url = (it.get("source_url") or "").strip()
                    title = re.sub(r"\W+", "", (it.get("title") or it.get("summary") or "").lower())[:80]
                    if (url and url in seen_urls) or (title and title in seen_titles):
                        continue
                    if url:
                        seen_urls.add(url)
                    if title:
                        seen_titles.add(title)
                    kept.append(it)
                obj[key] = kept


def apply_aliases_and_times(sections: dict, raw: dict, aliases: dict) -> None:
    by_url = {it.get("link"): it for it in raw.get("items", []) if it.get("link")}
    for sec in SECTIONS:
        obj = sections.get(sec)
        if obj is None:
            sections[sec] = [] if sec not in ("investment_banks", "fed_macro") else blank_sections()[sec]
            obj = sections[sec]
        for it in collect_items(obj):
            if sec == "investment_banks" and "institution" in it:
                it["institution"] = normalise_institution(it["institution"], aliases)
            src = by_url.get(it.get("source_url"))
            if src:
                utc = parse_dt(it.get("published_at_utc")) or parse_dt(src.get("published_at_utc"))
                ts = normalise(utc, src.get("timestamp_inferred", False))
                for k in ("published_at_utc", "published_at_et", "published_at_bj", "us_market_session"):
                    it.setdefault(k, ts[k])
            elif it.get("published_at_utc"):
                utc = parse_dt(it["published_at_utc"])
                ts = normalise(utc)
                it.setdefault("published_at_et", ts["published_at_et"])
                it.setdefault("published_at_bj", ts["published_at_bj"])
                it.setdefault("us_market_session", ts["us_market_session"])


def enforce_schema(sections: dict) -> dict:
    clean = blank_sections()
    ib = sections.get("investment_banks") or {}
    if isinstance(ib, dict):
        clean["investment_banks"]["consensus_note"] = str(ib.get("consensus_note") or "")
        clean["investment_banks"]["items"] = [x for x in ib.get("items", []) if isinstance(x, dict)]
    fm = sections.get("fed_macro") or {}
    if isinstance(fm, dict):
        clean["fed_macro"]["data_releases"] = [x for x in fm.get("data_releases", []) if isinstance(x, dict)]
        clean["fed_macro"]["events"] = [x for x in fm.get("events", []) if isinstance(x, dict)]
    for sec in ("x_headlines", "mag7", "trump", "semi_ai"):
        v = sections.get(sec)
        clean[sec] = [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []
    return clean


def build_prompt(raw: dict, aliases: dict, target_date: date_type) -> tuple[str, str]:
    compact = [
        {
            "section": it["section"], "title": it["title"], "summary": it["summary"],
            "link": it["link"], "published_at_utc": it["published_at_utc"],
            "us_market_session": it["us_market_session"],
        }
        for it in raw.get("items", [])[:180]
    ]
    system = (
        "你是严谨的全球宏观与科技事件编辑。只输出一个合法 JSON 对象，不要 Markdown 代码块，不要解释。"
        "规则：1) 剔除梗图、口水话、八卦、重复通稿；2) 所有事实陈述用 1-2 句客观中文，保留关键数字，禁用情绪化形容词；"
        "3) 跨板块去重铁律：同一事件只能归入最相关的一个主板块，特朗普相关政策/出口管制一律归入 trump；"
        "4) 投行名称按给定字典标准化，重点提取观点变更（上调/下调/新发）；5) 无高价值动态的板块返回 []。\n"
        "严格输出以下 6 板块 JSON Schema："
        '{"investment_banks":{"consensus_note":"一句话提炼当前最大预期差","items":[{"institution":"","stance":"","action":"","current_view":"","key_driver":"","source_url":""}]},'
        '"x_headlines":[{"author":"","published_at_utc":"","published_at_bj":"","us_market_session":"","summary":"","market_relevance":"","source_url":""}],'
        '"mag7":[{"ticker":"","title":"","published_at_utc":"","published_at_bj":"","us_market_session":"","summary":"","transmission_chain":["","",""],"source_url":""}],'
        '"fed_macro":{"data_releases":[{"indicator":"","previous":"","forecast":"","actual":"","published_at_utc":""}],'
        '"events":[{"title":"","published_at_utc":"","published_at_bj":"","us_market_session":"","summary":"","source_url":""}]},'
        '"trump":[{"tag":"","title":"","published_at_utc":"","published_at_bj":"","us_market_session":"","summary":"","transmission_chain":["","",""],"falsification_point":"","source_url":""}],'
        '"semi_ai":[{"tag":"","title":"","published_at_utc":"","published_at_bj":"","us_market_session":"","summary":"","transmission_chain":["","",""],"falsification_point":"","source_url":""}]}'
    )
    user = (
        f"目标日期：{target_date.isoformat()}\n"
        f"投行实体字典：{json.dumps(aliases, ensure_ascii=False)}\n"
        f"抓取条目：{json.dumps(compact, ensure_ascii=False)}"
    )
    return system, user


def call_llm(env: dict, system: str, user: str) -> dict:
    import urllib.request
    url = env["LLM_BASE_URL"].rstrip("/") + "/chat/completions"
    payload = json.dumps({
        "model": env["LLM_MODEL"],
        "response_format": {"type": "json_object"},
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "temperature": 0.2,
    }).encode("utf-8")
    req = urllib.request.Request(
        url, data=payload,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {env['LLM_API_KEY']}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    text = body["choices"][0]["message"]["content"].strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I)
    return json.loads(text)


def mock_sections(target_date: date_type) -> dict:
    """Deterministic illustrative data covering all 6 sections (no real-news claims)."""
    d = target_date.isoformat()
    ts_bank = f"{d}T13:30:00Z"
    ts_pre = f"{d}T12:00:00Z"
    ts_open = f"{d}T15:30:00Z"
    ts_after = f"{d}T21:00:00Z"
    return {
        "investment_banks": {
            "consensus_note": "最大预期差集中在通胀黏性是否迫使美联储在下次会议重新上调终端利率路径。",
            "items": [
                {
                    "institution": "Morgan Stanley", "stance": "偏鹰", "action": "上调加息预期",
                    "current_view": "年内剩余两次会议各加息 25bp，终端利率 4.75%-5.00%",
                    "key_driver": "核心服务通胀回落慢于预期，名义增长保持韧性",
                    "source_url": "https://news.google.com/rss/search?q=Morgan+Stanley+Fed",
                },
                {
                    "institution": "Goldman Sachs", "stance": "中性偏鹰", "action": "维持预测",
                    "current_view": "下次会议按兵不动概率 65%，首次降息时点推迟至下半年",
                    "key_driver": "就业增量放缓与工资增速仍高于 2% 通胀目标兼容水平",
                    "source_url": "https://www.goldmansachs.com/insights/rss.xml",
                },
            ],
        },
        "x_headlines": [
            {
                "author": "@elonmusk",
                "published_at_utc": ts_pre,
                "published_at_bj": normalise(parse_dt(ts_pre))["published_at_bj"],
                "us_market_session": market_session(parse_dt(ts_pre)),
                "summary": "演示条目：就 AI 算力扩张与芯片采购节奏发表公开表态，未给出具体订单金额。",
                "market_relevance": "可能影响 AI 加速卡供应链与数据中心 CapEx 预期，需以公司公告核验。",
                "source_url": "https://news.google.com/rss/search?q=Elon+Musk+AI+chip",
            }
        ],
        "mag7": [
            {
                "ticker": "NVDA", "title": "演示条目：数据中心业务指引与出口合规进展",
                "published_at_utc": ts_open,
                "published_at_bj": normalise(parse_dt(ts_open))["published_at_bj"],
                "us_market_session": market_session(parse_dt(ts_open)),
                "summary": "演示条目：季度数据中心收入与下季指引保持增长，管理层提示部分区域出货受许可约束。",
                "transmission_chain": ["业绩与指引披露", "AI 算力链盈利预期修正", "上游代工与先进封装排产"],
                "source_url": "https://news.google.com/rss/search?q=Nvidia+earnings+guidance",
            },
            {
                "ticker": "MSFT", "title": "演示条目：云业务资本开支节奏更新",
                "published_at_utc": ts_pre,
                "published_at_bj": normalise(parse_dt(ts_pre))["published_at_bj"],
                "us_market_session": market_session(parse_dt(ts_pre)),
                "summary": "演示条目：云与 AI 基础设施 CapEx 维持上行，折旧年限假设未变更。",
                "transmission_chain": ["资本开支指引", "数据中心电力与散热需求", "自由现金流折现与估值分母"],
                "source_url": "https://news.google.com/rss/search?q=Microsoft+CapEx+AI",
            },
        ],
        "fed_macro": {
            "data_releases": [
                {"indicator": "Core PCE YoY", "previous": "2.8%", "forecast": "2.9%", "actual": "3.0%", "published_at_utc": ts_bank}
            ],
            "events": [
                {
                    "title": "演示条目：美联储官员就通胀路径表态",
                    "published_at_utc": ts_open,
                    "published_at_bj": normalise(parse_dt(ts_open))["published_at_bj"],
                    "us_market_session": market_session(parse_dt(ts_open)),
                    "summary": "演示条目：强调数据依赖，未预设下次会议结论；利率路径仍取决于后续通胀与就业读数。",
                    "source_url": "https://news.google.com/rss/search?q=Fed+Powell+inflation",
                }
            ],
        },
        "trump": [
            {
                "tag": "管制", "title": "演示条目：芯片出口许可与关税口径调整",
                "published_at_utc": ts_after,
                "published_at_bj": normalise(parse_dt(ts_after))["published_at_bj"],
                "us_market_session": market_session(parse_dt(ts_after)),
                "summary": "演示条目：行政层面提出收紧特定制程设备出口许可并评估新一轮关税清单，具体生效日期待官方文本确认。",
                "transmission_chain": ["出口许可范围变化", "半导体设备与代工订单再分配", "全球科技板块风险溢价"],
                "falsification_point": "若 30 日内未发布正式规则文本或豁免范围扩大至主要厂商，则收紧逻辑失效。",
                "source_url": "https://news.google.com/rss/search?q=Trump+export+control+chip",
            }
        ],
        "semi_ai": [
            {
                "tag": "供应链", "title": "演示条目：先进封装产能与模型发布节奏",
                "published_at_utc": ts_pre,
                "published_at_bj": normalise(parse_dt(ts_pre))["published_at_bj"],
                "us_market_session": market_session(parse_dt(ts_pre)),
                "summary": "演示条目：上游先进封装扩产计划与新一代模型训练投入同步上行，交付周期仍是主要约束。",
                "transmission_chain": ["封装与 HBM 产能扩张", "AI 芯片交付周期", "云厂商算力供给与推理单价"],
                "falsification_point": "若下季度封装产能利用率低于 85%，则供给紧张假设需下修。",
                "source_url": "https://news.google.com/rss/search?q=TSMC+ASML+semiconductor+CapEx",
            }
        ],
    }


def synthesise(target_date: date_type, mock: bool = False) -> dict:
    cfg = load_yaml_config()
    aliases = cfg.get("entity_aliases", {})
    raw_path = BASE / "raw" / f"{target_date.isoformat()}.json"
    raw = json.loads(raw_path.read_text(encoding="utf-8")) if raw_path.exists() else {
        "date": target_date.isoformat(),
        "coverage_window_utc": f"{target_date.isoformat()}T00:00:00Z / {target_date.isoformat()}T23:59:59Z",
        "source_stats": {"total_fetched": 0, "failed_sources": []},
        "items": [],
    }
    env = load_env()
    mode = "MOCK" if mock or not env.get("LLM_API_KEY") else "LLM"
    if mode == "MOCK":
        if not mock:
            log.warning("LLM_API_KEY not detected; falling back to MOCK data")
        sections = enforce_schema(mock_sections(target_date))
    else:
        try:
            system, user = build_prompt(raw, aliases, target_date)
            sections = enforce_schema(call_llm(env, system, user))
        except Exception as exc:  # noqa: BLE001
            log.warning("LLM call failed (%s); falling back to MOCK data", exc)
            mode = "MOCK"
            sections = enforce_schema(mock_sections(target_date))

    apply_aliases_and_times(sections, raw, aliases)
    cross_section_dedupe(sections)
    stats = dict(raw.get("source_stats", {}))
    stats.setdefault("total_fetched", len(raw.get("items", [])))
    stats.setdefault("failed_sources", [])
    result = {
        "date": target_date.isoformat(),
        "status": "DRAFT",
        "mode": mode,
        "coverage_window_utc": raw.get("coverage_window_utc", ""),
        "source_stats": stats,
        "sections": sections,
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / f"{target_date.isoformat()}.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    log.info("Wrote %s (mode=%s)", out, mode)
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description="Synthesise 6-section structured brief")
    ap.add_argument("--date", help="YYYY-MM-DD (default: today)")
    ap.add_argument("--mock", action="store_true", help="Force deterministic mock data")
    args = ap.parse_args()
    try:
        d = datetime.strptime(args.date, "%Y-%m-%d").date() if args.date else datetime.now(timezone.utc).date()
    except ValueError:
        log.error("--date must be YYYY-MM-DD")
        return 2
    synthesise(d, args.mock)
    return 0


if __name__ == "__main__":
    sys.exit(main())
