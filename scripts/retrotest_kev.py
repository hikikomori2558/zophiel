#!/usr/bin/env python3
"""Ретротест 1.1.б (ТЗ): телеметрия пост-2021 кейса — Log4Shell / Citrix Bleed.

Проверяет на исторических данных:
  1) детектор 3.9.3 на ряду kev.added (полная история с 2021 из одного фетча);
  2) лаг между первым текстовым сигналом в НАШЕМ корпусе (FD/oss/HN, items канонические)
     и датой добавления CVE в KEV — операционная метрика «время на реакцию» (ТЗ 3.8.3).

  python scripts/retrotest_kev.py
"""

import json
from collections import Counter
from pathlib import Path

from common import ROOT  # noqa: F401

from zophiel.collector.net import build_client, fetch_url
from zophiel import config
from zophiel.detect import detect_series
from zophiel.telemetry import KEV_URL, kev_daily_counts, parse_kev

CASES = [
    {
        "name": "Log4Shell",
        "cve": "CVE-2021-44228",
        "kev_date": "2021-12-10",
        "text_where": "(lower(i.title) LIKE '%log4shell%' OR lower(i.title) LIKE '%log4j%' "
                      "OR lower(i.body) LIKE '%log4shell%')",
        "since": "2021-11-01", "until": "2021-12-31",
    },
    {
        "name": "Citrix Bleed",
        "cve": "CVE-2023-4966",
        "kev_date": "2023-10-18",
        "text_where": "(lower(i.title) LIKE '%citrix bleed%' OR i.title LIKE '%CVE-2023-4966%' "
                      "OR lower(i.body) LIKE '%cve-2023-4966%')",
        "since": "2023-09-01", "until": "2023-11-30",
    },
]


def kev_series(conn, client, cfg):
    row = conn.execute(
        "SELECT ts, value FROM telemetry_series WHERE series='kev.added'").fetchall()
    if not row:
        resp = fetch_url(client, KEV_URL, accept=(200,))
        counts = kev_daily_counts(parse_kev(resp.content))
        return sorted(counts.items())
    return sorted((r["ts"], r["value"]) for r in row)


def main() -> int:
    import sqlite3

    conn = sqlite3.connect(config.db_path())
    conn.row_factory = sqlite3.Row
    try:
        with build_client(config.settings()) as client:
            series = kev_series(conn, client, config.settings())

        print(f"Ряд kev.added: {len(series)} дней ({series[0][0]} .. {series[-1][0]})")
        anomalies = detect_series(series, z_thresh=3.0)
        waves = [a for a in anomalies if a["value"] >= 10]
        print(f"\nДетектор: {len(anomalies)} аномалий (z>=3), из них >=10 добавлений/сутки: {len(waves)}")
        for a in waves[:10]:
            print(f"  {a['ts']}: +{a['value']:.0f} CVE (среднее {a['mean']:.1f}, z={a['z']:.1f})")

        print()
        for case in CASES:
            first = conn.execute(
                f"""SELECT MIN(i.published_at) d, COUNT(*) n FROM items i
                    WHERE i.is_duplicate = 0 AND i.passed_prefilter = 1
                      AND i.published_at >= '{case['since']}' AND i.published_at < '{case['until']}'
                      AND {case['text_where']}"""
            ).fetchone()
            per_day = Counter()
            for r in conn.execute(
                f"""SELECT substr(i.published_at, 1, 10) d FROM items i
                    WHERE i.is_duplicate = 0 AND i.passed_prefilter = 1
                      AND i.published_at >= '{case['since']}' AND i.published_at < '{case['until']}'
                      AND {case['text_where']}"""
            ):
                per_day[r["d"]] += 1
            text_date = (first["d"] or "")[:10]
            lag = None
            if text_date:
                from datetime import date

                d1 = date.fromisoformat(text_date)
                d2 = date.fromisoformat(case["kev_date"])
                lag = (d2 - d1).days
            print(f"== {case['name']} ({case['cve']}) ==")
            print(f"  первый текстовый сигнал в корпусе: {text_date or 'не найден'} "
                  f"({first['n']} items в окне)")
            if per_day:
                top_days = sorted(per_day.items())[:5]
                print(f"  текст/сутки (первые дни): {top_days}")
            print(f"  добавлен в KEV: {case['kev_date']}")
            print(f"  лаг текст -> KEV: {lag} дн." if lag is not None else "  лаг: не определён")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
