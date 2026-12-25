"""Ветка B, ТЗ 3.8/3.9: бесплатные фиды KEV / EPSS / ThreatFox — парсеры и серии.

- KEV: суточный JSON CISA, полная история dateAdded (1 запрос).
- EPSS: публичный постраничный API FIRST (бесплатный bulk-CSV умер вместе с
  epss.empire.us — NXDOMAIN), ~380 страниц по 1000, троттлинг.
- ThreatFox: публичный recent-export abuse.ch, формат {"<id>": [{ioc...}]}.
"""

from __future__ import annotations

import json
import time
from collections import Counter
from typing import Dict, Iterator, List

KEV_URL = "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"
EPSS_URL = "https://api.first.org/data/v1/epss"
TF_URL = "https://threatfox.abuse.ch/export/json/recent/"


def parse_kev(raw: bytes) -> List[dict]:
    d = json.loads(raw)
    return d.get("vulnerabilities", [])


def kev_daily_counts(vulns: List[dict]) -> Counter:
    return Counter(v["dateAdded"][:10] for v in vulns if v.get("dateAdded"))


def epss_pages(client, page: int = 1000, delay: float = 0.35, start_offset: int = 0) -> Iterator[dict]:
    """Итератор по всему каталогу EPSS (суточный снапшот), с ретраями и resume по offset."""
    from .collector.net import fetch_url

    offset = start_offset
    while True:
        r = fetch_url(client, EPSS_URL, params={"limit": page, "offset": offset},
                      retries=8, backoff_base=2.0)
        d = r.json()
        data = d.get("data", [])
        if not data:
            return
        for row in data:
            yield row
        offset += page
        if offset >= int(d.get("total", 0)):
            return
        time.sleep(delay)


def parse_threatfox(raw: bytes, today: str) -> Counter:
    """Счётчик свежих IOC по семействам малвари (только first_seen == сегодня)."""
    d = json.loads(raw)
    fams: Counter = Counter()
    if not isinstance(d, dict):
        return fams
    for _id, lst in d.items():
        if not isinstance(lst, list):
            continue
        for ioc in lst:
            if not isinstance(ioc, dict):
                continue
            fs = (ioc.get("first_seen_utc") or "")[:10]
            if fs == today:
                fam = ioc.get("malware_printable") or ioc.get("malware") or "unknown"
                fams[fam] += 1
    return fams
