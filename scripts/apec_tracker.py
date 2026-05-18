#!/usr/bin/env python3
"""Track APEC meeting progress and agenda topics from official public sources."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import html
import json
import os
import re
import sys
import textwrap
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / "config" / "apec_tracker.json"
DATA_DIR = ROOT / "data"
REPORTS_DIR = ROOT / "reports"
STATE_PATH = DATA_DIR / "state.json"
LATEST_JSON_PATH = DATA_DIR / "latest.json"
LATEST_REPORT_PATH = REPORTS_DIR / "latest.md"
LATEST_HTML_PATH = REPORTS_DIR / "latest.html"
USER_AGENT = "apec-tracker/1.0 (+local automation; official public sources)"


class LinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[tuple[str, str]] = []
        self._current_href: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "a":
            attrs_dict = dict(attrs)
            self._current_href = attrs_dict.get("href")
            self._text = []

    def handle_data(self, data: str) -> None:
        if self._current_href:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a" and self._current_href:
            self.links.append((self._current_href, clean_text(" ".join(self._text))))
            self._current_href = None
            self._text = []


@dataclass
class FetchResult:
    url: str
    status: int
    text: str


def now_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def load_config(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)


def fetch(url: str, timeout: int = 30, retries: int = 2) -> FetchResult:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    last_error = ""
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                charset = resp.headers.get_content_charset() or "utf-8"
                return FetchResult(url=resp.geturl(), status=resp.status, text=raw.decode(charset, errors="replace"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            return FetchResult(url=url, status=exc.code, text=body)
        except urllib.error.URLError as exc:
            last_error = str(exc.reason)
        except TimeoutError as exc:
            last_error = str(exc)
        if attempt < retries:
            time.sleep(1.5 * (attempt + 1))
    return FetchResult(url=url, status=0, text=last_error)


def fetch_json(url: str, timeout: int = 30) -> Any:
    result = fetch(url, timeout=timeout)
    if result.status >= 400:
        raise RuntimeError(f"HTTP {result.status} while fetching {url}")
    return json.loads(result.text)


def with_query(url: str, params: dict[str, Any]) -> str:
    parts = urllib.parse.urlsplit(url)
    query = urllib.parse.urlencode(params, doseq=True)
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))


def absolute_url(base: str, url: str) -> str:
    return urllib.parse.urljoin(base, url)


def is_document_or_outcome_link(url: str, label: str) -> bool:
    lowered = url.lower()
    label_lowered = label.lower()
    blocked_label_fragments = ("skip to", "back to", "toggle", "home", "who we are", "what we do")
    if any(fragment in label_lowered for fragment in blocked_label_fragments):
        return False
    if "/meeting-papers/listings" in lowered:
        return False
    if lowered.endswith(".pdf"):
        return True
    if "mddb.apec.org/documents/" in lowered:
        return True
    if "/docs/default-source/" in lowered:
        return True
    if "/meeting-papers/" in lowered and "/listings/" not in lowered:
        return True
    return False


def clean_text(value: str) -> str:
    value = html.unescape(value)
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def strip_html(markup: str) -> str:
    markup = re.sub(r"(?is)<(script|style|noscript).*?</\1>", " ", markup)
    markup = re.sub(r"(?is)<br\s*/?>", "\n", markup)
    markup = re.sub(r"(?is)</p>|</div>|</li>|</h[1-6]>", "\n", markup)
    text = re.sub(r"(?is)<[^>]+>", " ", markup)
    return clean_text(text)


def stable_id(prefix: str, *parts: str) -> str:
    digest = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]
    return f"{prefix}_{digest}"


def item_fingerprint(item: dict[str, Any], ignore: set[str] | None = None) -> str:
    ignore = ignore or set()
    relevant = {k: v for k, v in item.items() if k not in ignore}
    payload = json.dumps(relevant, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def parse_iso(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def fetch_events(config: dict[str, Any]) -> list[dict[str, Any]]:
    events = fetch_json(config["calendar_endpoint"], timeout=int(config.get("fetch_timeout_seconds", 30)))
    normalized = []
    for event in events:
        title = clean_text(event.get("title", ""))
        start = event.get("start", "")
        normalized.append(
            {
                "id": stable_id("event", title, start, event.get("type", "")),
                "source_id": event.get("id"),
                "title": title,
                "date": clean_text(event.get("date", "")),
                "start": start,
                "end": event.get("end", ""),
                "location": clean_text(event.get("type", "")),
                "description": clean_text(event.get("description", "")),
                "url": absolute_url(config["official_site"], event.get("url", "")) if event.get("url") else "",
                "source": "APEC Events Calendar",
            }
        )
    return normalized


def fetch_articles(config: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for page in range(1, int(config["article_pages"]) + 1):
        url = with_query(
            config["articles_endpoint"],
            {"page": page, "itemsPerPage": int(config["items_per_page"])},
        )
        payload = fetch_json(url, timeout=int(config.get("fetch_timeout_seconds", 30)))
        for article in payload.get("items", []):
            article_url = absolute_url(config["official_site"], article.get("url", ""))
            key = article_url or article.get("title", "")
            if not key or key in seen:
                continue
            seen.add(key)
            items.append(
                {
                    "id": stable_id("article", key),
                    "title": clean_text(article.get("title", "")),
                    "date": clean_text(article.get("date", "")),
                    "type": clean_text(article.get("type", "")),
                    "desc": clean_text(article.get("desc", "")),
                    "url": article_url,
                    "source": "APEC Newsroom",
                }
            )
    return items


def enrich_articles_and_find_docs(
    articles: list[dict[str, Any]], config: dict[str, Any]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    docs: list[dict[str, Any]] = []
    errors: list[str] = []
    detail_limit = int(config["article_detail_limit"])
    detail_timeout = int(config.get("detail_fetch_timeout_seconds", 10))
    for article in articles[:detail_limit]:
        if not article.get("url"):
            continue
        result = fetch(article["url"], timeout=detail_timeout, retries=1)
        if result.status == 0 or result.status >= 400:
            detail = f": {result.text}" if result.text else ""
            errors.append(f"{article['url']} -> HTTP {result.status}{detail}")
            continue
        text = strip_html(result.text)
        article["excerpt"] = textwrap.shorten(text, width=700, placeholder="...")
        parser = LinkParser()
        parser.feed(result.text)
        for href, label in parser.links:
            abs_url = absolute_url(article["url"], href)
            if not is_document_or_outcome_link(abs_url, label):
                continue
            docs.append(
                {
                    "id": stable_id("doc", abs_url),
                    "title": label or abs_url.rsplit("/", 1)[-1],
                    "url": abs_url,
                    "found_on": article["url"],
                    "source": "Discovered from APEC article page",
                }
            )
    for url in config.get("seed_urls", []):
        if "mddb.apec.org" in url.lower() or url.lower().endswith(".pdf"):
            docs.append(
                {
                    "id": stable_id("doc", url),
                    "title": url.rsplit("/", 1)[-1] or url,
                    "url": url,
                    "found_on": "config.seed_urls",
                    "source": "Configured source",
                }
            )
    deduped = {doc["id"]: doc for doc in docs}
    return articles, list(deduped.values()), errors


def topic_scores(text: str, topics: dict[str, list[str]]) -> list[dict[str, Any]]:
    lowered = text.lower()
    scored: list[dict[str, Any]] = []
    for topic, keywords in topics.items():
        hits = sorted({kw for kw in keywords if kw.lower() in lowered})
        if hits:
            scored.append({"topic": topic, "score": len(hits), "hits": hits[:8]})
    scored.sort(key=lambda row: (-row["score"], row["topic"]))
    return scored[:4]


def attach_topics(items: list[dict[str, Any]], config: dict[str, Any]) -> None:
    for item in items:
        corpus = " ".join(
            str(item.get(key, ""))
            for key in ("title", "desc", "description", "excerpt", "location", "date")
        )
        item["topics"] = topic_scores(corpus, config["topics"])


def load_state() -> dict[str, Any]:
    if not STATE_PATH.exists():
        return {"items": {}}
    with STATE_PATH.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def diff_snapshot(snapshot: dict[str, Any], state: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    old_items = state.get("items", {})
    changes: dict[str, list[dict[str, Any]]] = {"new": [], "updated": []}
    for group in ("events", "articles", "documents"):
        for item in snapshot[group]:
            fp = item_fingerprint(item, ignore={"excerpt"})
            previous = old_items.get(item["id"])
            record = {"group": group, "fingerprint": fp, "item": item}
            if not previous:
                changes["new"].append(record)
            elif previous.get("fingerprint") != fp:
                changes["updated"].append(record)
    return changes


def save_state(snapshot: dict[str, Any]) -> None:
    state_items: dict[str, Any] = {}
    for group in ("events", "articles", "documents"):
        for item in snapshot[group]:
            state_items[item["id"]] = {
                "group": group,
                "fingerprint": item_fingerprint(item, ignore={"excerpt"}),
                "title": item.get("title", ""),
                "url": item.get("url", ""),
            }
    with STATE_PATH.open("w", encoding="utf-8") as fh:
        json.dump({"updated_at": snapshot["generated_at"], "items": state_items}, fh, ensure_ascii=False, indent=2)


def save_latest_json(snapshot: dict[str, Any]) -> None:
    with LATEST_JSON_PATH.open("w", encoding="utf-8") as fh:
        json.dump(snapshot, fh, ensure_ascii=False, indent=2)


def event_status(event: dict[str, Any], now: dt.datetime) -> str:
    start = parse_iso(event.get("start"))
    end = parse_iso(event.get("end"))
    if start and start.tzinfo is None:
        start = start.replace(tzinfo=dt.timezone.utc)
    if end and end.tzinfo is None:
        end = end.replace(tzinfo=dt.timezone.utc)
    if start and end and start <= now <= end:
        return "进行中"
    if start and now < start:
        return "即将开始"
    if end and now > end:
        return "已结束"
    return "时间待确认"


def format_topics(item: dict[str, Any]) -> str:
    topics = item.get("topics", [])
    if not topics:
        return "未匹配"
    return "；".join(row["topic"] for row in topics[:3])


def line_for_item(item: dict[str, Any]) -> str:
    url = item.get("url") or item.get("found_on") or ""
    suffix = f" | {url}" if url else ""
    date = item.get("date") or item.get("start") or ""
    return f"- {date} `{item.get('title', '')}` | 议题：{format_topics(item)}{suffix}"


def render_report(snapshot: dict[str, Any], changes: dict[str, list[dict[str, Any]]]) -> str:
    generated_at = snapshot["generated_at"]
    lines: list[str] = [
        "# APEC 会议进程与议题追踪",
        "",
        f"生成时间：{generated_at}",
        "",
        "## 本次变更",
        "",
    ]
    if not changes["new"] and not changes["updated"]:
        lines.append("- 未发现新增或变更。")
    else:
        for label, key in (("新增", "new"), ("更新", "updated")):
            if changes[key]:
                lines.append(f"### {label}")
                for change in changes[key][:30]:
                    item = change["item"]
                    group = {"events": "会议", "articles": "新闻/成果", "documents": "文件"}[change["group"]]
                    lines.append(f"- [{group}] {item.get('date') or item.get('start') or ''} {item.get('title', '')} {item.get('url', '')}")
                lines.append("")

    now = now_utc()
    lines.extend(["", "## 会议进程", ""])
    for event in sorted(snapshot["events"], key=lambda row: row.get("start", "")):
        status = event_status(event, now)
        lines.append(
            f"- [{status}] {event.get('date', '')} | {event.get('title', '')} | {event.get('location', '')} | 议题：{format_topics(event)}"
        )

    lines.extend(["", "## 最新新闻/成果", ""])
    for article in snapshot["articles"][:20]:
        lines.append(line_for_item(article))

    lines.extend(["", "## 发现的会议文件/成果链接", ""])
    if snapshot["documents"]:
        for doc in snapshot["documents"][:30]:
            lines.append(f"- {doc.get('title', '')} | {doc.get('url', '')}")
    else:
        lines.append("- 本次未从文章详情中发现新的公开文件链接。")

    if snapshot.get("errors"):
        lines.extend(["", "## 抓取告警", ""])
        for error in snapshot["errors"][:20]:
            lines.append(f"- {error}")

    lines.extend(
        [
            "",
            "## 数据源",
            "",
            "- APEC Events Calendar: https://www.apec.org/engage-with-us/events-calendar",
            "- APEC Newsroom: https://www.apec.org/what-we-achieved/newsroom",
            "- APEC Meeting Document Database: https://mddb.apec.org/Pages/default.aspx",
        ]
    )
    return "\n".join(lines) + "\n"


def html_link(url: str, label: str) -> str:
    if not url:
        return html.escape(label)
    return f'<a href="{html.escape(url)}">{html.escape(label)}</a>'


def render_topic_badges(item: dict[str, Any]) -> str:
    topics = item.get("topics", [])
    if not topics:
        return '<span class="badge muted">未匹配</span>'
    return "".join(f'<span class="badge">{html.escape(row["topic"])}</span>' for row in topics[:3])


def render_change_cards(changes: dict[str, list[dict[str, Any]]]) -> str:
    if not changes["new"] and not changes["updated"]:
        return '<p class="empty">未发现新增或变更。</p>'
    group_labels = {"events": "会议", "articles": "新闻/成果", "documents": "文件"}
    blocks: list[str] = []
    for label, key in (("新增", "new"), ("更新", "updated")):
        if not changes[key]:
            continue
        cards = []
        for change in changes[key][:20]:
            item = change["item"]
            date = item.get("date") or item.get("start") or ""
            title = item.get("title", "")
            url = item.get("url", "")
            group = group_labels[change["group"]]
            cards.append(
                f"""
                <article class="card compact">
                  <div class="meta"><span>{html.escape(group)}</span><span>{html.escape(date)}</span></div>
                  <h3>{html_link(url, title)}</h3>
                </article>
                """
            )
        blocks.append(f'<h2>{label}</h2><div class="stack">{"".join(cards)}</div>')
    return "".join(blocks)


def render_html_report(snapshot: dict[str, Any], changes: dict[str, list[dict[str, Any]]]) -> str:
    generated_at = snapshot["generated_at"]
    now = now_utc()
    current_events = []
    upcoming_events = []
    past_events = []
    for event in sorted(snapshot["events"], key=lambda row: row.get("start", "")):
        status = event_status(event, now)
        if status == "进行中":
            current_events.append(event)
        elif status == "即将开始":
            upcoming_events.append(event)
        else:
            past_events.append(event)

    def event_card(event: dict[str, Any]) -> str:
        status = event_status(event, now)
        return f"""
        <article class="card">
          <div class="meta"><span>{html.escape(status)}</span><span>{html.escape(event.get("date", ""))}</span></div>
          <h3>{html.escape(event.get("title", ""))}</h3>
          <p>{html.escape(event.get("location", ""))}</p>
          <div class="badges">{render_topic_badges(event)}</div>
        </article>
        """

    def article_card(article: dict[str, Any]) -> str:
        desc = article.get("desc", "")
        return f"""
        <article class="card">
          <div class="meta"><span>{html.escape(article.get("type", ""))}</span><span>{html.escape(article.get("date", ""))}</span></div>
          <h3>{html_link(article.get("url", ""), article.get("title", ""))}</h3>
          <p>{html.escape(desc)}</p>
          <div class="badges">{render_topic_badges(article)}</div>
        </article>
        """

    def doc_card(doc: dict[str, Any]) -> str:
        return f"""
        <article class="card compact">
          <h3>{html_link(doc.get("url", ""), doc.get("title", ""))}</h3>
        </article>
        """

    event_sections = []
    if current_events:
        event_sections.append(f'<h2>进行中</h2><div class="stack">{"".join(event_card(e) for e in current_events)}</div>')
    if upcoming_events:
        event_sections.append(f'<h2>即将开始</h2><div class="stack">{"".join(event_card(e) for e in upcoming_events)}</div>')
    event_sections.append(f'<h2>近期会议</h2><div class="stack">{"".join(event_card(e) for e in past_events[-12:])}</div>')

    articles = "".join(article_card(article) for article in snapshot["articles"][:18])
    docs = "".join(doc_card(doc) for doc in snapshot["documents"][:20]) or '<p class="empty">本次未发现公开文件链接。</p>'
    errors = "".join(f"<li>{html.escape(error)}</li>" for error in snapshot.get("errors", [])[:20])
    errors_section = f"<section><h2>抓取告警</h2><ul>{errors}</ul></section>" if errors else ""

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <meta name="format-detection" content="telephone=no">
  <title>APEC 会议追踪</title>
  <style>
    :root {{
      color-scheme: light;
      --bg: #f6f7f9;
      --panel: #ffffff;
      --text: #18202a;
      --muted: #637083;
      --line: #dfe4ea;
      --accent: #0958d9;
      --accent-soft: #e8f1ff;
      --green: #147a48;
      --shadow: 0 1px 2px rgba(17, 24, 39, .08);
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      background: var(--bg);
      color: var(--text);
      font: 16px/1.55 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      letter-spacing: 0;
      -webkit-text-size-adjust: 100%;
    }}
    header {{
      position: sticky;
      top: 0;
      z-index: 10;
      padding: calc(env(safe-area-inset-top) + 14px) 16px 12px;
      background: rgba(246, 247, 249, .94);
      border-bottom: 1px solid var(--line);
      backdrop-filter: blur(16px);
    }}
    main {{ max-width: 720px; margin: 0 auto; padding: 14px 14px calc(env(safe-area-inset-bottom) + 28px); }}
    h1 {{ margin: 0; font-size: 22px; line-height: 1.2; }}
    h2 {{ margin: 24px 2px 10px; font-size: 18px; line-height: 1.25; }}
    h3 {{ margin: 6px 0 8px; font-size: 17px; line-height: 1.35; }}
    p {{ margin: 0; color: var(--muted); }}
    a {{ color: var(--accent); text-decoration: none; }}
    a:active {{ opacity: .72; }}
    .subhead {{ margin-top: 6px; font-size: 13px; color: var(--muted); }}
    .summary {{
      display: grid;
      grid-template-columns: repeat(3, 1fr);
      gap: 8px;
      margin: 12px 0 4px;
    }}
    .metric {{
      padding: 10px 8px;
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      box-shadow: var(--shadow);
    }}
    .metric strong {{ display: block; font-size: 20px; line-height: 1.1; }}
    .metric span {{ display: block; margin-top: 3px; color: var(--muted); font-size: 12px; }}
    .stack {{ display: grid; gap: 10px; }}
    .card {{
      padding: 14px;
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      box-shadow: var(--shadow);
      overflow-wrap: anywhere;
    }}
    .card.compact {{ padding: 12px; }}
    .meta {{
      display: flex;
      flex-wrap: wrap;
      gap: 6px 10px;
      color: var(--muted);
      font-size: 12px;
      line-height: 1.3;
    }}
    .meta span:first-child {{ color: var(--green); font-weight: 600; }}
    .badges {{ display: flex; flex-wrap: wrap; gap: 6px; margin-top: 10px; }}
    .badge {{
      display: inline-flex;
      max-width: 100%;
      padding: 4px 7px;
      border-radius: 7px;
      background: var(--accent-soft);
      color: #164a91;
      font-size: 12px;
      line-height: 1.25;
    }}
    .badge.muted {{ background: #eef0f3; color: var(--muted); }}
    .empty {{ padding: 12px 2px; }}
    ul {{ margin: 8px 0 0; padding-left: 20px; }}
    footer {{ margin-top: 28px; padding-top: 12px; border-top: 1px solid var(--line); color: var(--muted); font-size: 12px; }}
    @media (prefers-color-scheme: dark) {{
      :root {{
        color-scheme: dark;
        --bg: #111418;
        --panel: #1a1f26;
        --text: #f2f5f8;
        --muted: #a4afbd;
        --line: #303846;
        --accent: #72a7ff;
        --accent-soft: #162844;
        --green: #6ed39d;
        --shadow: none;
      }}
      header {{ background: rgba(17, 20, 24, .94); }}
      .badge {{ color: #c9dcff; }}
    }}
  </style>
</head>
<body>
  <header>
    <h1>APEC 会议追踪</h1>
    <div class="subhead">生成时间：{html.escape(generated_at)}</div>
  </header>
  <main>
    <section class="summary" aria-label="追踪统计">
      <div class="metric"><strong>{len(snapshot["events"])}</strong><span>会议</span></div>
      <div class="metric"><strong>{len(snapshot["articles"])}</strong><span>新闻/成果</span></div>
      <div class="metric"><strong>{len(snapshot["documents"])}</strong><span>文件入口</span></div>
    </section>
    <section>
      <h2>本次变更</h2>
      {render_change_cards(changes)}
    </section>
    <section>
      <h2>会议进程</h2>
      {"".join(event_sections)}
    </section>
    <section>
      <h2>最新新闻/成果</h2>
      <div class="stack">{articles}</div>
    </section>
    <section>
      <h2>文件/成果链接</h2>
      <div class="stack">{docs}</div>
    </section>
    {errors_section}
    <footer>
      数据源：APEC Events Calendar、APEC Newsroom、APEC Meeting Document Database。
    </footer>
  </main>
</body>
</html>
"""


def notify_webhook(report: str, changes: dict[str, list[dict[str, Any]]]) -> None:
    webhook = os.environ.get("APEC_WEBHOOK_URL")
    if not webhook:
        return
    changed_count = len(changes["new"]) + len(changes["updated"])
    if changed_count == 0:
        return
    payload = json.dumps(
        {
            "text": f"APEC 追踪发现 {changed_count} 条新增/更新。\n\n{report[:3500]}",
        },
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        webhook,
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        resp.read()


def run(config_path: Path, brief: bool) -> int:
    ensure_dirs()
    config = load_config(config_path)
    errors: list[str] = []
    events = fetch_events(config)
    articles = fetch_articles(config)
    articles, documents, detail_errors = enrich_articles_and_find_docs(articles, config)
    errors.extend(detail_errors)
    attach_topics(events, config)
    attach_topics(articles, config)

    snapshot = {
        "generated_at": now_utc().astimezone().isoformat(timespec="seconds"),
        "events": events,
        "articles": articles,
        "documents": documents,
        "errors": errors,
    }
    state = load_state()
    changes = diff_snapshot(snapshot, state)
    report = render_report(snapshot, changes)
    html_report = render_html_report(snapshot, changes)

    timestamp = dt.datetime.now().strftime("%Y-%m-%d_%H%M%S")
    report_path = REPORTS_DIR / f"{timestamp}.md"
    html_path = REPORTS_DIR / f"{timestamp}.html"
    report_path.write_text(report, encoding="utf-8")
    html_path.write_text(html_report, encoding="utf-8")
    LATEST_REPORT_PATH.write_text(report, encoding="utf-8")
    LATEST_HTML_PATH.write_text(html_report, encoding="utf-8")
    save_latest_json(snapshot)
    save_state(snapshot)
    try:
        notify_webhook(report, changes)
    except Exception as exc:
        print(f"Webhook notification failed: {exc}", file=sys.stderr)

    if brief:
        print(f"new={len(changes['new'])} updated={len(changes['updated'])} report={LATEST_HTML_PATH}")
    else:
        print(f"Wrote {LATEST_REPORT_PATH}")
        print(f"Wrote {LATEST_HTML_PATH}")
        print(f"Wrote {LATEST_JSON_PATH}")
        print(f"New: {len(changes['new'])}; updated: {len(changes['updated'])}; errors: {len(errors)}")
    return 0


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Track APEC meetings, articles, documents, and agenda topics.")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="Path to config JSON.")
    parser.add_argument("--brief", action="store_true", help="Print one-line run summary.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    return run(args.config, args.brief)


if __name__ == "__main__":
    raise SystemExit(main())
