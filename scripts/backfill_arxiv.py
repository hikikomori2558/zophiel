#!/usr/bin/env python3
"""Бэкфилл arXiv cs.CR (ТЗ 3.1.5, окно новизны + ретротест 1.1.а).

  python scripts/backfill_arxiv.py --months 12                       # от сегодня вглубь
  python scripts/backfill_arxiv.py --period 2014-01:2016-12          # точный диапазон (ретротесты)
  python scripts/backfill_arxiv.py --months 12 --start 500           # продолжить со смещения

Постраничный коммит: обрыв на середине не теряет уже записанное. Повторный запуск безопасен
(дедуп по guid). Для глубокой истории используйте --period: смещения >~10000 arXiv отдаёт 500.
"""

import argparse
import sys

from common import ROOT  # noqa: F401

from zophiel import config
from zophiel.collector import save_raw
from zophiel.collector.arxiv import backfill, backfill_period
from zophiel.collector.base import utcnow
from zophiel.collector.net import build_client
from zophiel.db import connect, source_row, sync_sources
from zophiel.pipeline.dedup import upsert_item
from zophiel.pipeline.prefilter import Prefilter
from zophiel.textutil import truncate


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--months", type=float, default=0.0)
    ap.add_argument("--period", help="точный диапазон 'YYYY-MM:YYYY-MM' (включительно), для ретротестов")
    ap.add_argument("--source", default="arxiv-cs-cr")
    ap.add_argument("--start", type=int, default=0, help="продолжить с offset (только для --months)")
    args = ap.parse_args()
    if not args.period and not args.months:
        ap.error("нужен --months или --period")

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

        started = utcnow()
        total_new = total_dup = 0
        last_key = args.start
        mode = f"period={args.period}" if args.period else f"months={args.months}, offset={args.start}"
        print(f"Бэкфилл arXiv cs.CR: {mode} (пауза {cfg['collector']['arxiv_delay_s']}с между страницами)")

        try:
            with build_client(cfg) as client:
                if args.period:
                    p_from, p_to = args.period.split(":")
                    pages = backfill_period(client, cfg, p_from.strip(), p_to.strip())
                else:
                    pages = backfill(client, cfg, args.months, start_from=args.start)
                for key, page in pages:
                    new = dup = 0
                    for it in page:
                        it.body = truncate(it.body, body_cap)
                        it.raw_extra["raw_path"] = save_raw(args.source, it)
                        if upsert_item(conn, it, row, pf) == "new":
                            new += 1
                        else:
                            dup += 1
                    conn.commit()
                    total_new += new
                    total_dup += dup
                    last_key = key
                    print(f"  {key}: +{new} new, всего new={total_new}")
        except Exception as e:
            print(f"ОБРЫВ на {last_key}: {type(e).__name__}: {e}")
            if not args.period:
                print(f"Продолжить: python scripts/backfill_arxiv.py --months {args.months} "
                      f"--start {last_key + 100}")
            return 2

        conn.execute(
            """INSERT INTO run_metrics (run_id, stage, started_at, finished_at, items_seen,
               items_new, items_dup, notes) VALUES (?, 'backfill_arxiv', ?, ?, ?, ?, ?, ?)""",
            (started[:16], started, utcnow(), total_new + total_dup, total_new, total_dup, mode),
        )
        conn.commit()
        print(f"OK: новых {total_new}, дубликатов {total_dup}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
