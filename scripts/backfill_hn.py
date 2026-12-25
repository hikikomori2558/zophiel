#!/usr/bin/env python3
"""Бэкфилл Hacker News (Algolia) по месяцам и запросам (ТЗ 3.1.5, ретротест 1.1.а).

  python scripts/backfill_hn.py --months 12
"""

import argparse
from datetime import datetime, timezone

from common import ROOT  # noqa: F401

from zophiel import config
from zophiel.collector import save_raw
from zophiel.collector.base import utcnow
from zophiel.collector.hn import fetch_month, _queries_from
from zophiel.collector.net import build_client
from zophiel.db import connect, source_row, sync_sources
from zophiel.pipeline.dedup import upsert_item
from zophiel.pipeline.prefilter import Prefilter
from zophiel.textutil import truncate


def _month_list(months: float):
    """Последние `months` месяцев: список (year, month) от старых к новым, включая текущий."""
    now = datetime.now(timezone.utc)
    out = []
    y, m = now.year, now.month
    n = int(months) + (1 if months % 1 else 0)
    for _ in range(n):
        out.append((y, m))
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return list(reversed(out))


def _period_list(period: str):
    """'YYYY-MM:YYYY-MM' -> список (year, month) от старых к новым, включительно."""
    p_from, p_to = period.split(":")
    y1, m1 = int(p_from[:4]), int(p_from[5:7])
    y2, m2 = int(p_to[:4]), int(p_to[5:7])
    out = []
    y, m = y1, m1
    while (y, m) <= (y2, m2):
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--months", type=float, default=0.0)
    ap.add_argument("--period", help="точный диапазон 'YYYY-MM:YYYY-MM' (включительно), для ретротестов")
    ap.add_argument("--source", default="hacker-news")
    args = ap.parse_args()
    if not args.period and not args.months:
        ap.error("нужен --months или --period")
    month_list = _period_list(args.period) if args.period else _month_list(args.months)

    cfg = config.settings()
    conn = connect()
    try:
        sync_sources(conn, config.load_sources())
        row = source_row(conn, args.source)
        if row is None:
            print(f"источник {args.source} не найден в sources.yaml")
            return 1
        pf = Prefilter(config.load_keywords())
        body_cap = int(cfg.get("text", {}).get("max_body_chars", 4000))
        queries = _queries_from(row)

        started = utcnow()
        total_new = total_dup = 0
        print(f"Бэкфилл HN: {args.period or f'{args.months:.0f} мес.'}, запросов на месяц: {len(queries)}")
        with build_client(cfg) as client:
            for (y, m) in month_list:
                items = fetch_month(client, cfg, queries, y, m)
                new = dup = 0
                for it in items:
                    it.body = truncate(it.body, body_cap)
                    it.raw_extra["raw_path"] = save_raw(args.source, it)
                    if upsert_item(conn, it, row, pf) == "new":
                        new += 1
                    else:
                        dup += 1
                conn.commit()
                total_new += new
                total_dup += dup
                print(f"  {y}-{m:02d}: seen={len(items)} new={new} dup={dup}")

        conn.execute(
            """INSERT INTO run_metrics (run_id, stage, started_at, finished_at, items_seen,
               items_new, items_dup, notes) VALUES (?, 'backfill_hn', ?, ?, ?, ?, ?, ?)""",
            (started[:16], started, utcnow(), total_new + total_dup, total_new, total_dup,
             f"months={args.months}"),
        )
        conn.commit()
        print(f"OK: новых {total_new}, дубликатов {total_dup} (пересечение запросов/месяцев)")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
