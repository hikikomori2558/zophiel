#!/usr/bin/env python3
"""Семантическая дедупликация — уровень 3 (ТЗ 3.2.1): косинус >= 0.97.

Перепечатки с изменённым заголовком ловятся векторами. Канонический item — самый ранний
в компоненте связности; остальные помечаются is_duplicate=1, их источники переносятся
на канонический (source_count растёт — сигнал значимости 3.2.2).
"""

import argparse
from collections import defaultdict

from common import ROOT  # noqa: F401

from zophiel.collector.base import utcnow
from zophiel.db import connect, init_db
from zophiel.graph import knn_scan, load_matrix

THRESHOLD = 0.97


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--threshold", type=float, default=THRESHOLD)
    ap.add_argument("--limit", type=int, default=0, help="только первые N items (тесты)")
    args = ap.parse_args()

    conn = connect()
    try:
        ids, X, dates = load_matrix(conn)
        if args.limit:
            ids, X, dates = ids[: args.limit], X[: args.limit], dates[: args.limit]
        print(f"Корпус: {len(ids)} items, порог {args.threshold}")

        # union-find по семантическим рёбрам
        parent = list(range(len(ids)))

        def find(a):
            while parent[a] != a:
                parent[a] = parent[parent[a]]
                a = parent[a]
            return a

        def union(a, b):
            ra, rb = find(a), find(b)
            if ra == rb:
                return
            # канонический — более ранний по дате (при равенстве — меньший id)
            if (dates[ra], ids[ra]) <= (dates[rb], ids[rb]):
                parent[rb] = ra
            else:
                parent[ra] = rb

        n_edges = 0
        for i, j, s in knn_scan(X, k=10, min_sim=args.threshold):
            if i < j or i > j:  # любое направление — это одно и то же ребро пары
                union(i, j)
                n_edges += 1

        groups = defaultdict(list)
        for i in range(len(ids)):
            groups[find(i)].append(i)

        n_dup = 0
        for root, members in groups.items():
            if len(members) < 2:
                continue
            canonical_pos = min(members, key=lambda p: (dates[p], ids[p]))
            canonical_id = ids[canonical_pos]
            for p in members:
                if p == canonical_pos:
                    continue
                dup_id = ids[p]
                conn.execute(
                    "INSERT OR IGNORE INTO item_sources (item_id, source_id, first_seen_at) "
                    "SELECT ?, source_id, first_seen_at FROM item_sources WHERE item_id = ?",
                    (canonical_id, dup_id),
                )
                conn.execute(
                    "UPDATE items SET is_duplicate = 1, cluster_id = ?, novelty = NULL "
                    "WHERE id = ? AND is_duplicate = 0",
                    (canonical_id, dup_id),
                )
                conn.execute(
                    "UPDATE items SET source_count = "
                    "(SELECT COUNT(*) FROM item_sources WHERE item_id = ?) WHERE id = ?",
                    (canonical_id, canonical_id),
                )
                n_dup += 1
        conn.execute(
            """INSERT INTO run_metrics (run_id, stage, started_at, finished_at, items_seen,
               items_dup, notes) VALUES (?, 'dedup_semantic', ?, ?, ?, ?, ?)""",
            (utcnow()[:16], utcnow(), utcnow(), len(ids), n_dup,
             f"threshold={args.threshold}, edges={n_edges}"),
        )
        conn.commit()
        print(f"OK: рёбер >= {args.threshold}: {n_edges}, новых дубликатов помечено: {n_dup}")
        multi = conn.execute(
            "SELECT COUNT(*) FROM items WHERE is_duplicate = 0 AND source_count > 1"
        ).fetchone()[0]
        print(f"Канонических items с source_count > 1 теперь: {multi}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
