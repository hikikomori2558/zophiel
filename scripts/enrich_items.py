#!/usr/bin/env python3
"""CVE-обогащение items (ТЗ 3.8.2) — без LLM: регулярка по заголовку/тексту.

Для каждого канонического тематического item без enrichment: извлечь CVE-идентификаторы,
связать с cve_facts (EPSS/KEV) и записать в enrichment. Идемпотентно: уже обогащённые
items пропускаются; значения обновляет fetch_telemetry при суточном обновлении cve_facts.
"""

import re

from common import ROOT  # noqa: F401

from zophiel.collector.base import utcnow
from zophiel.db import connect, init_db

CVE_RE = re.compile(r"\bCVE-(\d{4})-(\d{4,7})\b", re.IGNORECASE)


def extract_cves(title: str, body: str, max_year: int = 2026):
    out = set()
    for y, n in CVE_RE.findall((title or "") + "\n" + (body or "")):
        if 1999 <= int(y) <= max_year:
            out.add(f"CVE-{y}-{n.upper()}")
    return out


def main() -> int:
    init_db()
    conn = connect()
    try:
        facts = {
            r[0]: (r[1], r[2], r[3])
            for r in conn.execute("SELECT cve, epss, kev_date, threatfox FROM cve_facts")
        }
        rows = conn.execute(
            """SELECT i.id, i.title, i.body FROM items i
               WHERE i.is_duplicate = 0 AND i.passed_prefilter = 1
                 AND NOT EXISTS (SELECT 1 FROM enrichment e WHERE e.item_id = i.id)"""
        ).fetchall()
        print(f"К обогащению: {len(rows)} items, известных CVE-фактов: {len(facts)}")

        n_items = n_rows = n_kev = 0
        for r in rows:
            cves = extract_cves(r["title"], r["body"])
            if not cves:
                # помечаем "нет CVE" пустой записью, чтобы не пересматривать каждый прогон
                conn.execute(
                    "INSERT OR IGNORE INTO enrichment (item_id, cve, checked_at) VALUES (?, '', ?)",
                    (r["id"], utcnow()),
                )
                continue
            n_items += 1
            for cve in cves:
                epss, kev_date, tf = facts.get(cve, (None, None, None))
                conn.execute(
                    """INSERT INTO enrichment (item_id, cve, epss, kev, threatfox_ioc, checked_at)
                       VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT(item_id, cve) DO UPDATE SET epss = excluded.epss,
                         kev = excluded.kev, checked_at = excluded.checked_at""",
                    (r["id"], cve, epss, 1 if kev_date else 0, 1 if tf else None, utcnow()),
                )
                n_rows += 1
                if kev_date:
                    n_kev += 1
            if n_rows % 20000 == 0:
                conn.commit()
        conn.commit()
        print(f"OK: items с CVE: {n_items}, строк enrichment: {n_rows}, из них KEV: {n_kev}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
