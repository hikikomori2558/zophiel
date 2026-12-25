#!/usr/bin/env python3
"""Бэкфилл архивов seclists.org (ТЗ 3.1.5, критический источник ретротеста 1.1.а).

Идёт от текущего месяца назад до --until-year включительно; 404 (месяц/лист ещё
не существовал) останавливает спуск. Один запрос на месяц, троттлинг 2с.

  python scripts/backfill_seclists.py --list fulldisclosure --until-year 2010
  python scripts/backfill_seclists.py --list oss-security  --until-year 2012
"""

import argparse
import time
from datetime import datetime, timezone

from common import ROOT  # noqa: F401

from zophiel import config
from zophiel.collector import save_raw
from zophiel.collector.base import utcnow
from zophiel.collector.net import FetchError, build_client
from zophiel.collector.seclists import _granularity, _list_name, fetch_period_page
from zophiel.db import connect, source_row, sync_sources
from zophiel.pipeline.dedup import upsert_item
from zophiel.pipeline.prefilter import Prefilter

SOURCE_NAMES = {"fulldisclosure": "seclists-fulldisclosure",
                "oss-security": "seclists-oss-security"}
DELAY_S = 2.0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", required=True, choices=list(SOURCE_NAMES))
    ap.add_argument("--until-year", type=int, required=True)
    args = ap.parse_args()

    cfg = config.settings()
    conn = connect()
    try:
        sync_sources(conn, config.load_sources())
        source_name = SOURCE_NAMES[args.list]
        row = source_row(conn, source_name)
        if row is None:
            print(f"источник {source_name} не найден")
            return 1
        pf = Prefilter(config.load_keywords())

        now = datetime.now(timezone.utc)
        list_name = _list_name(row)          # фактический путь архива (напр. oss-sec)
        granularity = _granularity(row)
        if granularity == "quarter":
            y, idx = now.year, (now.month - 1) // 3
            step_down = lambda y, i: (y - 1, 3) if i == 0 else (y, i - 1)
            label = lambda y, i: f"{y}-q{i + 1}"
            n_periods = 4
        else:
            y, idx = now.year, now.month - 1
            step_down = lambda y, i: (y - 1, 11) if i == 0 else (y, i - 1)
            label = lambda y, i: f"{y}-{i + 1:02d}"
            n_periods = 12
        started = utcnow()
        total_new = total_dup = 0
        print(f"Бэкфилл {args.list} ({granularity}): {label(y, idx)} назад до {args.until_year}, "
              f"троттлинг {DELAY_S}с/период")

        with build_client(cfg) as client:
            while y >= args.until_year:
                lab = label(y, idx)
                try:
                    items = fetch_period_page(client, cfg, list_name, granularity, y, idx)
                except FetchError as e:
                    print(f"  {lab}: {e} — стоп спуска")
                    break
                new = dup = 0
                for it in items:
                    it.raw_extra["raw_path"] = save_raw(source_name, it)
                    if upsert_item(conn, it, row, pf) == "new":
                        new += 1
                    else:
                        dup += 1
                conn.commit()
                total_new += new
                total_dup += dup
                print(f"  {lab}: {len(items)} писем, new={new} dup={dup} (всего new={total_new})")
                y, idx = step_down(y, idx)
                time.sleep(DELAY_S)

        conn.execute(
            """INSERT INTO run_metrics (run_id, stage, started_at, finished_at, items_seen,
               items_new, items_dup, notes) VALUES (?, 'backfill_seclists', ?, ?, ?, ?, ?, ?)""",
            (started[:16], started, utcnow(), total_new + total_dup, total_new, total_dup,
             f"list={args.list} until={args.until_year}"),
        )
        conn.commit()
        print(f"OK: новых {total_new}, дубликатов {total_dup}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
