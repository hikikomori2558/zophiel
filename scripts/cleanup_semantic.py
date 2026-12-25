#!/usr/bin/env python3
"""Семантическая чистка шума HN: эзамблевое правило (ревизия точности 30.09.2026).

off_topic = (скор близости к эталонному security-корпусу < порога) И (нет слабой
метки класса по словарю таксономии). Второе условие защищает редкие настоящие
security-items в серой полосе (0.55–0.70: 1–7% размечаемых) от ложного отсева.
Скор(item) = среднее косинусной близости к top-5 ближайшим эталонам.

  python scripts/cleanup_semantic.py --threshold 0.65 --apply
"""

import argparse

import numpy as np

from common import ROOT  # noqa: F401

from zophiel.db import connect

REF_SOURCES = ["arxiv-cs-cr", "project-zero", "portswigger-research", "trailofbits",
               "dfir-report", "simonwillison", "watchtowr", "specterops", "tldrsec"]


def load_vecs(conn, where, args=()):
    rows = conn.execute(
        f"""SELECT i.id, i.title, i.vector FROM items i
            JOIN sources s ON s.id = i.first_source_id
            WHERE i.vector IS NOT NULL AND i.is_duplicate = 0 AND i.passed_prefilter = 1
            AND s.name IN ({','.join('?' * len(REF_SOURCES))})""",
        REF_SOURCES,
    ).fetchall() if where == "ref" else conn.execute(where, args).fetchall()
    ids = [r["id"] for r in rows]
    titles = [r["title"] or "" for r in rows]
    X = np.zeros((len(rows), 384), dtype=np.float32)
    for i, r in enumerate(rows):
        v = np.frombuffer(r["vector"], dtype=np.float16).astype(np.float32)
        n = np.linalg.norm(v)
        X[i] = v / n if n > 0 else v
    return ids, titles, X


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--threshold", type=float, default=0.35)
    ap.add_argument("--top", type=int, default=5)
    ap.add_argument("--apply", action="store_true", help="иначе только отчёт")
    ap.add_argument("--source", default="hacker-news")
    args = ap.parse_args()

    conn = connect()
    try:
        _, ref_titles, R = load_vecs(conn, "ref")
        print(f"Эталонный набор: {R.shape[0]} items")

        src = conn.execute("SELECT id FROM sources WHERE name = ?", (args.source,)).fetchone()
        ids, titles, X = load_vecs(
            conn,
            """SELECT i.id, i.title, i.vector FROM items i
               WHERE i.vector IS NOT NULL AND i.is_duplicate = 0 AND i.passed_prefilter = 1
               AND i.first_source_id = ?""",
            (src["id"],),
        )
        print(f"Проверяем: {len(ids)} items {args.source}")

        scores = np.zeros(len(ids))
        chunk = 2048
        for s in range(0, len(ids), chunk):
            sims = X[s:s + chunk] @ R.T  # (chunk, |ref|)
            top = np.partition(sims, -args.top, axis=1)[:, -args.top:]
            scores[s:s + chunk] = top.mean(axis=1)

        print(f"\nРаспределение score: p10={np.percentile(scores,10):.3f} "
              f"p25={np.percentile(scores,25):.3f} p50={np.percentile(scores,50):.3f} "
              f"p75={np.percentile(scores,75):.3f} p90={np.percentile(scores,90):.3f}")

        below = scores < args.threshold
        # эзамбль: ниже порога, но со слабой меткой класса — оставляем (настоящий security)
        from zophiel.weak_labels import weak_label

        keep_labeled = np.zeros(len(ids), dtype=bool)
        for i in np.nonzero(below)[0]:
            if weak_label(titles[i] + "\n" + "") is not None:
                keep_labeled[i] = True
        off = below & ~keep_labeled
        print(f"Ниже порога {args.threshold}: {below.sum()} ({below.mean():.0%}); "
              f"спасено слабой меткой: {keep_labeled.sum()}; помечаем off_topic: {off.sum()}")

        order = np.argsort(scores)
        print("\n-- Примеры у порога (середина между релевантным и шумом) --")
        for i in order[max(0, int(off.sum()) - 4):int(off.sum()) + 4]:
            print(f"  {scores[i]:.3f} {'[OFF]' if off[i] else '[KEEP]'} {titles[i][:75]}")
        print("\n-- Самые 'шумные' --")
        for i in order[:5]:
            print(f"  {scores[i]:.3f} {titles[i][:75]}")
        print("\n-- Самые 'тематические' --")
        for i in order[-5:]:
            print(f"  {scores[i]:.3f} {titles[i][:75]}")

        if args.apply:
            conn.executemany(
                "UPDATE items SET passed_prefilter = 0, prefilter_reason = 'off_topic:semantic' "
                "WHERE id = ?",
                [(ids[i],) for i in np.nonzero(off)[0]],
            )
            conn.commit()
            print(f"\nПомечено off_topic:semantic: {int(off.sum())}")
        else:
            print("\n(dry-run; --apply для пометки)")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
