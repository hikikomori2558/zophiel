#!/usr/bin/env python3
"""Исторический проход Novelty Engine (ТЗ 3.5) + сводка по распределению и топ-items.

  python scripts/run_novelty.py                 # весь корпус
  python scripts/run_novelty.py --since 2016-01-01
"""

import argparse
import time

import numpy as np

from common import ROOT  # noqa: F401

from zophiel import config
from zophiel.collector.base import utcnow
from zophiel.db import connect, init_db
from zophiel.novelty import NoveltyConfig, historical_pass, load_corpus, store, trailing_percentile


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", help="только items с published_at >= YYYY-MM-DD")
    ap.add_argument("--until", help="только items с published_at < YYYY-MM-DD (ретротесты)")
    args = ap.parse_args()

    conn = connect()
    try:
        ncfg_raw = config.settings().get("novelty", {})
        ncfg = NoveltyConfig(
            window_days=int(ncfg_raw.get("window_days", 90)),
            top_k=int(ncfg_raw.get("top_k", 5)),
        )
        corpus = load_corpus(conn)
        if args.since:
            corpus = [c for c in corpus if c[0].strftime("%Y-%m-%d") >= args.since]
        if args.until:
            corpus = [c for c in corpus if c[0].strftime("%Y-%m-%d") < args.until]
        print(f"Корпус: {len(corpus)} items "
              f"({corpus[0][0].date() if corpus else '—'} .. {corpus[-1][0].date() if corpus else '—'}), "
              f"окно {ncfg.window_days}д, top-k {ncfg.top_k}")

        t0 = time.time()
        results = historical_pass(corpus, ncfg)
        n_stored = store(conn, results)
        print(f"Новизна записана: {n_stored} items ({time.time() - t0:.0f}с)")

        # перцентили внутри trailing-окна и топ по ним
        with_pct = trailing_percentile(results, corpus)
        valid = [(iid, nov, pct) for iid, nov, pct in with_pct if nov and nov > 0]
        novs = np.array([v for _, v, _ in valid])
        print(f"\nРаспределение новизны: mean={novs.mean():.3f} p50={np.percentile(novs, 50):.3f} "
              f"p90={np.percentile(novs, 90):.3f} p95={np.percentile(novs, 95):.3f} "
              f"p99={np.percentile(novs, 99):.3f}")

        # топ-лист — только свежий срез корпуса (последние 90 дней): в начале корпуса
        # новизна тривиально высока из-за короткой истории
        top_recent = []
        if corpus:
            from datetime import timedelta

            recent_from = corpus[-1][0] - timedelta(days=90)
            recent_ids = {c[1] for c in corpus if c[0] >= recent_from}
            top_recent = sorted((v for v in valid if v[0] in recent_ids), key=lambda x: -x[2])[:15]
        print("\nТоп-15 по trailing-перцентили, последние 90 дней корпуса (кандидаты для LLM, этап 3):")
        for iid, nov, pct in top_recent:
            r = conn.execute(
                "SELECT title, published_at FROM items WHERE id = ?", (iid,)
            ).fetchone()
            print(f"  p{pct * 100:5.1f} nov={nov:.3f} {r['published_at'][:10]} {(r['title'] or '')[:80]}")

        conn.execute(
            """INSERT INTO run_metrics (run_id, stage, started_at, finished_at, items_seen, notes)
               VALUES (?, 'novelty', ?, ?, ?, ?)""",
            (utcnow()[:16], utcnow(), utcnow(), len(corpus),
             f"window={ncfg.window_days}d k={ncfg.top_k} stored={n_stored}"),
        )
        conn.commit()
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
