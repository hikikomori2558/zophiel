"""Общая инфраструктура графового подхода: матрица корпуса и чанковый kNN-скан.

Графовый контур ТЗ: семантическая дедупликация (3.2.1 ур.3) и кластеризация Leiden (10.1b).
"""

from __future__ import annotations

import sqlite3
from typing import Iterator, List, Tuple

import numpy as np


def load_matrix(conn: sqlite3.Connection, since: str = "", until: str = "") -> Tuple[List[int], np.ndarray, List[str]]:
    """Канонические items с векторами (+ опц. фильтр дат). Возвращает (ids, X float32, dates)."""
    q = """SELECT id, vector, published_at FROM items
           WHERE vector IS NOT NULL AND is_duplicate = 0 AND published_at IS NOT NULL
             AND passed_prefilter = 1"""
    args: List = []
    if since:
        q += " AND published_at >= ?"
        args.append(since)
    if until:
        q += " AND published_at < ?"
        args.append(until)
    q += " ORDER BY published_at"
    rows = conn.execute(q, args).fetchall()
    ids = [r["id"] for r in rows]
    dates = [r["published_at"] for r in rows]
    X = np.zeros((len(rows), 384), dtype=np.float32)
    for i, r in enumerate(rows):
        v = np.frombuffer(r["vector"], dtype=np.float16).astype(np.float32)
        n = np.linalg.norm(v)
        X[i] = v / n if n > 0 else v
    return ids, X, dates


def knn_scan(X: np.ndarray, k: int, min_sim: float, chunk: int = 512) -> Iterator[Tuple[int, int, float]]:
    """Чанковый перебор: пары (i, j, sim), где j в top-k соседей i и sim >= min_sim.
    Память: chunk×N float32 на чанк (при N=40k, chunk=512 это ~78 МБ)."""
    N = X.shape[0]
    for start in range(0, N, chunk):
        end = min(start + chunk, N)
        sims = X[start:end] @ X.T  # (chunk, N)
        kk = min(k + 1, N)
        idx = np.argpartition(sims, -kk, axis=1)[:, -kk:]
        for row in range(end - start):
            i = start + row
            for j in idx[row]:
                if j == i:
                    continue
                s = float(sims[row, j])
                if s >= min_sim:
                    yield i, int(j), s
