"""arXiv cs.CR: инкрементальный сбор + бэкфилл (ТЗ 3.1.5, ретротест 1.1.а).

Этикет API: пауза >=3с между постраничными запросами (настраивается в settings.yaml).
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import List

import feedparser

from ..textutil import normalize_url, strip_html
from .base import FetchedItem, struct_to_iso
from .net import fetch_url

API = "https://export.arxiv.org/api/query"
SEARCH_QUERY = "cat:cs.CR"


def _parse_entries(content: bytes) -> List[FetchedItem]:
    parsed = feedparser.parse(content)
    items: List[FetchedItem] = []
    for e in parsed.entries:
        arxiv_id = e.get("id", "").rsplit("/abs/", 1)[-1]  # напр. 2401.01234v1
        if not arxiv_id:
            continue
        title = " ".join(strip_html(e.get("title", "")).split())
        body = " ".join(strip_html(e.get("summary", "")).split())
        authors = ", ".join(a.get("name", "") for a in e.get("authors", [])[:5])
        categories = [t.get("term", "") for t in e.get("tags", []) if t.get("term")]
        items.append(
            FetchedItem(
                guid="arxiv:" + arxiv_id,
                url_norm=normalize_url(e.get("id", "")),
                title=title or "(untitled)",
                body=body,
                published_at=struct_to_iso(e.get("published_parsed")),
                raw_extra={"authors": authors, "categories": categories},
            )
        )
    return items


def _fetch_page(client, cfg: dict, start: int, max_results: int = 100) -> List[FetchedItem]:
    c = cfg["collector"]
    resp = fetch_url(
        client,
        API,
        params={
            "search_query": SEARCH_QUERY,
            "sortBy": "submittedDate",
            "sortOrder": "descending",
            "start": start,
            "max_results": max_results,
        },
        retries=8,  # arXiv периодически отдаёт транзиентные 500 на пагинации
        backoff_base=float(c.get("backoff_base_s", 2.0)),
    )
    return _parse_entries(resp.content)


def _delay(cfg: dict) -> None:
    time.sleep(float(cfg["collector"].get("arxiv_delay_s", 3.0)))


def fetch_latest(row, client, cfg: dict) -> List[FetchedItem]:
    out: List[FetchedItem] = []
    for start in (0, 100):
        page = _fetch_page(client, cfg, start=start)
        out.extend(page)
        if len(page) < 100:
            break
        _delay(cfg)
    return out


def backfill(client, cfg: dict, months: float, start_from: int = 0):
    """Генератор страниц вглубь до границы месяцев; останавливается на статье старше cutoff.
    start_from — начальный offset (для возобновления после обрыва). Отдаёт страницы по мере
    готовности — вызывающий коммитит постранично (устойчивость к обрыву).
    ВНИМАНИЕ: arXiv отдаёт 500 при start>~10000 — для глубокой истории использовать backfill_period."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=months * 30.44)).strftime("%Y-%m-%d")
    start = start_from
    while True:
        page = _fetch_page(client, cfg, start=start)
        if not page:
            return
        for it in page:
            day = (it.published_at or "")[:10]
            if day and day < cutoff:
                return
        yield start, page
        if len(page) < 100:
            return
        start += 100
        _delay(cfg)


def _fetch_range_page(client, cfg: dict, day_from: str, day_to: str, start: int) -> List[FetchedItem]:
    """Страница date-range запроса (обходит лимит глубокой пагинации ~10k)."""
    c = cfg["collector"]
    resp = fetch_url(
        client,
        API,
        params={
        "search_query": (
            f'cat:cs.CR AND submittedDate:"{day_from}0000 TO {day_to}0000"'
        ),
            "sortBy": "submittedDate",
            "sortOrder": "ascending",
            "start": start,
            "max_results": 100,
        },
        retries=8,
        backoff_base=float(c.get("backoff_base_s", 2.0)),
    )
    return _parse_entries(resp.content)


def backfill_period(client, cfg: dict, period_from: str, period_to: str):
    """Генератор (chunk_key, items) помесячно от period_from до period_to (включительно),
    формат 'YYYY-MM'. Внутри месяца — постранично с start=0 (лимит пагинации не достигается).
    Для ретротестов и глубокой истории (ТЗ 1.1.а)."""
    y1, m1 = int(period_from[:4]), int(period_from[5:7])
    y2, m2 = int(period_to[:4]), int(period_to[5:7])
    y, m = y1, m1
    while (y, m) <= (y2, m2):
        ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
        day_from = f"{y:04d}{m:02d}01"
        day_to = f"{ny:04d}{nm:02d}01"
        start = 0
        while True:
            page = _fetch_range_page(client, cfg, day_from, day_to, start)
            if not page:
                break
            yield f"{y:04d}-{m:02d}@{start}", page
            if len(page) < 100:
                break
            start += 100
            _delay(cfg)
        y, m = (ny, nm)
        _delay(cfg)
