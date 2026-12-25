#!/usr/bin/env python3
"""Графовая кластеризация корпуса (ТЗ 10.1b): kNN-граф по эмбеддингам + Leiden.

Кластер = плотное скопление семантически близких items. Растущий во времени кластер
без устоявшегося названия — кандидат в «новый класс» в strongest sense ТЗ.

  python scripts/graph_clusters.py                          # весь корпус
  python scripts/graph_clusters.py --period 2016-01-01:2016-10-01   # ретротест
"""

import argparse
import json
from collections import Counter, defaultdict

import numpy as np

from common import ROOT  # noqa: F401

from zophiel.collector.base import utcnow
from zophiel.db import connect, init_db
from zophiel.graph import knn_scan, load_matrix


def month_counts(dates):
    return Counter(d[:7] for d in dates)


def top_terms(titles_by_cluster, cluster, vectorizer, tfidf_matrix, pos_by_id, n=6):
    rows = [pos_by_id[i] for i in titles_by_cluster[cluster]]
    mean = np.asarray(tfidf_matrix[rows].mean(axis=0)).ravel()
    terms = np.array(vectorizer.get_feature_names_out())
    top = terms[np.argsort(-mean)[:n]]
    return ", ".join(top)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--k", type=int, default=15)
    ap.add_argument("--min-sim", type=float, default=0.5)
    ap.add_argument("--resolution", type=float, default=1.0)
    ap.add_argument("--min-cluster", type=int, default=8)
    ap.add_argument("--period", help="YYYY-MM-DD:YYYY-MM-DD (publish-фильтр)")
    args = ap.parse_args()

    init_db()
    conn = connect()
    try:
        since, until = ("", "")
        if args.period:
            since, until = args.period.split(":")
        ids, X, dates = load_matrix(conn, since=since, until=until)
        N = len(ids)
        if N < 100:
            print(f"Слишком мало items с векторами: {N}")
            return 1
        print(f"Граф: {N} items, k={args.k}, min_sim={args.min_sim} "
              f"({dates[0][:10]} .. {dates[-1][:10]})")

        import igraph as ig
        import leidenalg

        edges = []
        weights = []
        edge_map = {}
        for i, j, s in knn_scan(X, k=args.k, min_sim=args.min_sim):
            key = (i, j) if i < j else (j, i)
            if key in edge_map:
                edge_map[key] = (edge_map[key] + s) / 2  # усредняем оба направления
            else:
                edge_map[key] = s
        edges = list(edge_map.keys())
        weights = list(edge_map.values())
        print(f"Рёбер: {len(edges)}")
        g = ig.Graph(n=N, edges=edges, directed=False)
        part = leidenalg.find_partition(
            g,
            leidenalg.RBConfigurationVertexPartition,
            weights=weights,
            resolution_parameter=args.resolution,
            seed=42,
            n_iterations=-1,
        )
        membership = part.membership
        n_clusters = len(set(membership))
        modularity = g.modularity(membership)
        print(f"Кластеров: {n_clusters}, модулярность {modularity:.4f}")

        # --- линия преемственности с прошлым прогоном (план п.4) ---
        prev_run = conn.execute(
            "SELECT run_id FROM graph_runs WHERE json_extract(params, '$.period') IS NULL "
            "AND built_at < ? ORDER BY n_items DESC, built_at DESC LIMIT 1",
            (utcnow(),),
        ).fetchone()
        lineage = {}
        if prev_run:
            prev_labels = dict(conn.execute(
                "SELECT item_id, cluster FROM graph_clusters WHERE run_id = ?",
                (prev_run["run_id"],),
            ).fetchall())
            if prev_labels:
                from collections import Counter

                new_members = defaultdict(list)
                for p in range(N):
                    new_members[membership[p]].append(p)
                matched = 0
                for c, mem in new_members.items():
                    if len(mem) < 8:
                        continue
                    old_counts = Counter(
                        prev_labels[ids[p]] for p in mem if ids[p] in prev_labels
                    )
                    if not old_counts:
                        continue
                    old_c, overlap = old_counts.most_common(1)[0]
                    old_size = sum(1 for v in prev_labels.values() if v == old_c)
                    jac = overlap / (len(mem) + old_size - overlap)
                    if jac >= 0.35:
                        lineage[str(c)] = {"from": old_c, "jaccard": round(jac, 3)}
                        matched += 1
                print(f"Преемственность: {matched} кластеров сопоставлены прошлому прогону "
                      f"({prev_run['run_id']}) по Jaccard >= 0.35")

        run_id = utcnow()[:19]
        params = {"k": args.k, "min_sim": args.min_sim, "resolution": args.resolution,
                  "period": args.period, "n_items": N, "min_cluster": args.min_cluster}
        conn.execute(
            "INSERT OR REPLACE INTO graph_runs (run_id, built_at, method, params, n_items, "
            "n_clusters, modularity) VALUES (?, ?, 'leiden', ?, ?, ?, ?)",
            (run_id, utcnow(), json.dumps(params), N, n_clusters, modularity),
        )
        conn.executemany(
            "INSERT OR REPLACE INTO graph_clusters (run_id, item_id, cluster) VALUES (?, ?, ?)",
            [(run_id, ids[i], membership[i]) for i in range(N)],
        )
        conn.commit()

        # --- отчёт: размеры, термины, рост ---
        from sklearn.feature_extraction.text import TfidfVectorizer

        titles_map = dict(conn.execute("SELECT id, title FROM items").fetchall())
        titles = [(titles_map.get(iid) or "") for iid in ids]

        vectorizer = TfidfVectorizer(max_features=6000, stop_words="english",
                                     token_pattern=r"(?u)\b[a-zA-Z][a-zA-Z0-9_\-]{2,}\b")
        tfidf = vectorizer.fit_transform(titles)

        by_cluster = defaultdict(list)
        for p in range(N):
            by_cluster[membership[p]].append(p)

        # «сейчас» для расчёта роста — последний день корпуса (работает и для ретро-периодов)
        now = dates[-1]
        y, m = int(now[:4]), int(now[5:7])
        prev_months = []
        for _ in range(3):
            y, m = (y - 1, 12) if m == 1 else (y, m - 1)
            prev_months.append(f"{y:04d}-{m:02d}")
        last_month = now[:7]

        report = []
        for c, members in by_cluster.items():
            if len(members) < args.min_cluster:
                continue
            mdates = [dates[p] for p in members]
            mc = month_counts(mdates)
            last_cnt = mc.get(last_month, 0)
            prev_avg = np.mean([mc.get(pm, 0) for pm in prev_months])
            growth = last_cnt / max(prev_avg, 1e-9)
            mean_vec = np.asarray(tfidf[members].mean(axis=0)).ravel()
            terms = np.array(vectorizer.get_feature_names_out())
            top = ", ".join(terms[np.argsort(-mean_vec)[:6]])
            report.append((len(members), c, top, last_cnt, prev_avg, growth, mc))

        report.sort(key=lambda r: -r[0])
        print(f"\n== Топ-15 кластеров по размеру (>= {args.min_cluster} items) ==")
        for size, c, top, last_cnt, prev_avg, growth, mc in report[:15]:
            print(f"  [{size:>5}] c{c:<4} {top}")
            print(f"          месяц {last_month}: {last_cnt}, среднее за 3 пред. мес: "
                  f"{prev_avg:.1f}, рост x{growth:.1f}")

        big = [r for r in report if r[3] >= 5]
        big.sort(key=lambda r: -r[5])
        print(f"\n== Топ-10 растущих (посл. месяц >= 5 items) ==")
        for size, c, top, last_cnt, prev_avg, growth, mc in big[:10]:
            print(f"  рост x{growth:5.1f} [{size:>5}] c{c:<4} {top}")

        conn.execute(
            "UPDATE graph_runs SET notes = ? WHERE run_id = ?",
            (json.dumps({"top_clusters": [(r[1], r[0], r[2]) for r in report[:20]],
                         "lineage": lineage}, ensure_ascii=False), run_id),
        )
        conn.commit()
        print(f"\nrun_id={run_id} записан в graph_runs/graph_clusters")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
