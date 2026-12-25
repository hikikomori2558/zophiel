"""Hacker News через Algolia API (история с 2007; ТЗ 3.1.1, ретротест 1.1.а)."""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from typing import List

from ..textutil import normalize_url, strip_html
from .base import FetchedItem, iso_normalize
from .net import fetch_url

BASE = "https://hn.algolia.com/api/v1/search_by_date"
DEFAULT_QUERIES = ["security", "vulnerability", "exploit", "0day", "malware", "botnet",
                   "ransomware", "CVE-", "backdoor", "data breach"]


def _queries_from(row) -> List[str]:
    meta = json.loads(row["meta"] or "{}")
    return meta.get("queries") or DEFAULT_QUERIES


def _hit_to_item(h: dict) -> FetchedItem:
    oid = str(h.get("objectID") or "")
    url = h.get("url") or f"https://news.ycombinator.com/item?id={oid}"
    body = strip_html(h.get("story_text") or "")
    title = (h.get("title") or "").strip()
    return FetchedItem(
        guid="hn:" + oid,
        url_norm=normalize_url(url),
        title=title or "(untitled)",
        body=body,
        published_at=iso_normalize(h.get("created_at") or ""),
        raw_extra={"points": h.get("points"), "num_comments": h.get("num_comments")},
    )


def fetch_window(client, cfg: dict, queries: List[str], from_dt: datetime, to_dt: datetime,
                 max_pages: int = 10) -> List[FetchedItem]:
    """Все stories по запросам за окно [from_dt, to_dt); дедуп внутри окна по guid.
    advancedSyntax + кавычки: отключает prefix-matching Algolia ('exploit' не должен
    тянуть 'exploitation of shale gas')."""
    c = cfg["collector"]
    seen = {}
    for q in queries:
        page = 0
        while True:
            resp = fetch_url(
                client,
                BASE,
                params={
                    "tags": "story",
                    "query": f'"{q}"',
                    "advancedSyntax": "true",
                    "hitsPerPage": 1000,
                    "page": page,
                    "numericFilters": (
                        f"created_at_i>{int(from_dt.timestamp())},"
                        f"created_at_i<{int(to_dt.timestamp())}"
                    ),
                },
                retries=int(c.get("retries", 5)),
                backoff_base=float(c.get("backoff_base_s", 2.0)),
            )
            data = resp.json()
            for h in data.get("hits", []):
                item = _hit_to_item(h)
                if item.guid != "hn:" and item.guid not in seen:
                    seen[item.guid] = item
            nb_pages = int(data.get("nbPages") or 1)
            page += 1
            if page >= min(nb_pages, max_pages):
                break
            time.sleep(float(c.get("hn_delay_s", 0.5)))
        time.sleep(float(c.get("hn_delay_s", 0.5)))
    return list(seen.values())


def fetch_incremental(row, client, cfg: dict) -> List[FetchedItem]:
    meta = json.loads(row["meta"] or "{}")
    window_days = int(meta.get("incremental_window_days", 7))
    now = datetime.now(timezone.utc)
    return fetch_window(client, cfg, _queries_from(row), now - timedelta(days=window_days), now)


def fetch_month(client, cfg: dict, queries: List[str], year: int, month: int) -> List[FetchedItem]:
    from_dt = datetime(year, month, 1, tzinfo=timezone.utc)
    ny, nm = (year + 1, 1) if month == 12 else (year, month + 1)
    to_dt = datetime(ny, nm, 1, tzinfo=timezone.utc)
    return fetch_window(client, cfg, queries, from_dt, to_dt)
