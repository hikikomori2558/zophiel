"""Архивы mailing-листов seclists.org (Full Disclosure, oss-security) — ТЗ 3.1.1.

Индекс месяца содержит тему/автора/день каждого письма — один запрос на месяц,
без загрузки отдельных писем. Медленный источник: троттлинг, poll 24ч (инкремент —
текущий месяц).
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import List, Tuple

from ..textutil import strip_html
from .base import FetchedItem

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
          "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
BASE = "https://seclists.org"

ROW_RE = re.compile(
    r'<a name="(\d+)" href="\1">(.*?)</a>\s*<em>(.*?)\s*\((\w{3})\s*(\d{1,2})\)</em>',
    re.S,
)


def _list_name(row) -> str:
    import json

    meta = json.loads(row["meta"] or "{}")
    return meta.get("list") or row["url"].rstrip("/").split("/")[-1]


def _granularity(row) -> str:
    import json

    return json.loads(row["meta"] or "{}").get("granularity", "month")


def period_url(list_name: str, granularity: str, year: int, idx: int) -> str:
    """idx: 0-11 для month, 0-3 для quarter."""
    if granularity == "quarter":
        return f"{BASE}/{list_name}/{year}/q{idx + 1}/"
    return f"{BASE}/{list_name}/{year}/{MONTHS[idx]}/"


def parse_period(html: str, list_name: str, year: int) -> List[FetchedItem]:
    items: List[FetchedItem] = []
    for num, subject, author, mon3, day in ROW_RE.findall(html):
        try:
            mon_idx = MONTHS.index(mon3)
        except ValueError:
            continue
        subject = " ".join(strip_html(subject).split())
        if not subject:
            continue
        url = f"{BASE}/{list_name}/{year}/{MONTHS[mon_idx]}/{num}"
        published = f"{year:04d}-{mon_idx + 1:02d}-{int(day):02d}T12:00:00Z"
        items.append(
            FetchedItem(
                guid=url,
                url_norm=url.lower(),
                title=subject,
                body="",
                published_at=published,
                raw_extra={"author": strip_html(author).strip(), "list": list_name},
            )
        )
    return items


def fetch_period_page(client, cfg: dict, list_name: str, granularity: str,
                      year: int, idx: int) -> List[FetchedItem]:
    from .net import fetch_url

    resp = fetch_url(client, period_url(list_name, granularity, year, idx),
                     accept=(200,), retries=3)
    return parse_period(resp.text, list_name, year)


# совместимость со старыми вызовами
def month_url(list_name: str, year: int, mon_idx: int) -> str:
    return period_url(list_name, "month", year, mon_idx)


def parse_month(html: str, list_name: str, year: int) -> List[FetchedItem]:
    return parse_period(html, list_name, year)


def fetch_month(client, cfg: dict, list_name: str, year: int, mon_idx: int) -> List[FetchedItem]:
    return fetch_period_page(client, cfg, list_name, "month", year, mon_idx)


def fetch_incremental(row, client, cfg: dict) -> List[FetchedItem]:
    """Текущий период (месяц или квартал) — свежие письма появляются в его индексе."""
    now = datetime.now(timezone.utc)
    gran = _granularity(row)
    if gran == "quarter":
        return fetch_period_page(client, cfg, _list_name(row), gran,
                                 now.year, (now.month - 1) // 3)
    return fetch_period_page(client, cfg, _list_name(row), gran, now.year, now.month - 1)
