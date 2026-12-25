#!/usr/bin/env python3
"""Дофетч тел писем FD/oss-security для самых «новых» items (план п.6).

Листы сейчас векторизованы по темам писем; для items с новизной >= перцентиля
(по умолчанию p85) дофетчиваем тело письма со страницы seclists, обновляем body
и сбрасываем вектор — следующий embed_items пересчитает его с полным текстом.

  python scripts/fetch_message_bodies.py [--percentile 85] [--limit 2000]
"""

import argparse
import re
import time

import numpy as np

from common import ROOT  # noqa: F401

from zophiel import config
from zophiel.collector.net import build_client, fetch_url
from zophiel.db import connect

DELAY_S = 1.2
PRE_RE = re.compile(r"<pre[^>]*>(.*?)</pre>", re.S | re.I)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--percentile", type=float, default=85)
    ap.add_argument("--limit", type=int, default=2000)
    args = ap.parse_args()

    conn = connect()
    try:
        nov_rows = conn.execute(
            """SELECT novelty FROM items WHERE novelty IS NOT NULL AND is_duplicate=0
               AND passed_prefilter=1""").fetchall()
        thr = float(np.percentile([r["novelty"] for r in nov_rows], args.percentile))
        rows = conn.execute(
            """SELECT i.id, i.guid, i.title FROM items i
               JOIN sources s ON s.id = i.first_source_id
               WHERE s.type = 'seclists' AND i.is_duplicate = 0 AND i.passed_prefilter = 1
                 AND i.novelty >= ? AND (i.body IS NULL OR i.body = '')
               ORDER BY i.novelty DESC LIMIT ?""",
            (thr, args.limit),
        ).fetchall()
        print(f"Порог новизны p{args.percentile:g} = {thr:.3f}; к дофетчу: {len(rows)} писем "
              f"(троттлинг {DELAY_S}с)")

        cfg = config.settings()
        ok = empty = fail = 0
        with build_client(cfg) as client:
            for r in rows:
                try:
                    resp = fetch_url(client, r["guid"], accept=(200,), retries=2)
                except Exception:
                    fail += 1
                    time.sleep(DELAY_S)
                    continue
                m = PRE_RE.search(resp.text)
                text = m.group(1) if m else ""
                text = re.sub(r"<[^>]+>", " ", text)
                text = re.sub(r"\s{2,}", " ", text).strip()
                if text:
                    conn.execute(
                        "UPDATE items SET body = ?, vector = NULL WHERE id = ?",
                        (text[:4000], r["id"]),
                    )
                    conn.commit()  # короткие транзакции: не блокируем параллельные бэкфиллы
                    ok += 1
                else:
                    empty += 1
                if (ok + empty + fail) % 50 == 0:
                    conn.commit()
                    print(f"  {ok + empty + fail}/{len(rows)}: ok={ok} пусто={empty} ошибок={fail}")
                time.sleep(DELAY_S)
        conn.commit()
        print(f"OK: тела записаны {ok}, пустых {empty}, ошибок {fail}; векторы сброшены — "
              f"следующий embed_items пересчитает")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
