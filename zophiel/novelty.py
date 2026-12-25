"""Novelty Engine (ТЗ 3.5): топ-k близость к затухающему окну корпуса, исторический проход.

novelty(item) = 1 − (1/k)·Σ cos_sim(vec(item), top-k корпуса за окно N дней).
Прогон хронологический: каждый item сравнивается только с прошлым окном — имитация
работы системы в реальном времени, валидна и на исторических данных (ретротесты).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple

import numpy as np


@dataclass
class NoveltyConfig:
    window_days: int = 90
    top_k: int = 5
    min_window: int = 20      # меньше — новизна не определена (мало истории)
    decay_half_life_days: float = 45.0  # затухание веса соседей (ТЗ 3.5.2)


def load_corpus(conn: sqlite3.Connection) -> List[Tuple]:
    """(published_dt, item_id, vector float32) канонических items с вектором, хронологически."""
    rows = conn.execute(
        """SELECT id, published_at, fetched_at, vector FROM items
           WHERE vector IS NOT NULL AND is_duplicate = 0
             AND passed_prefilter = 1 AND published_at IS NOT NULL"""
    ).fetchall()
    corpus = []
    for r in rows:
        dt = datetime.strptime(r["published_at"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
        vec = np.frombuffer(r["vector"], dtype=np.float16).astype(np.float32)
        # лёгкая перенормализация после float16-округления
        n = np.linalg.norm(vec)
        if n > 0:
            vec = vec / n
        corpus.append((dt, r["id"], vec))
    corpus.sort(key=lambda x: (x[0], x[1]))
    return corpus


def historical_pass(corpus: List[Tuple], cfg: NoveltyConfig) -> List[Tuple[int, Optional[float]]]:
    """Для каждого item — новизна относительно окна [t−window_days, t].
    Возвращает [(item_id, novelty|None)].

    Реализация: предвыделенные матрица векторов и массив дней, оконные срезы-views,
    векторное затухание — O(N) python-кода, вся тяжесть в BLAS-матмножении."""
    k = cfg.top_k
    N = len(corpus)
    M = np.zeros((N, corpus[0][2].shape[0]), dtype=np.float32)
    days = np.zeros(N, dtype=np.float64)  # эпоха-дни для векторного затухания
    results: List[Tuple[int, Optional[float]]] = []
    lo = 0
    for hi, (dt, item_id, vec) in enumerate(corpus):
        day = dt.timestamp() / 86400.0
        days[hi] = day
        M[hi] = vec
        cutoff_day = day - cfg.window_days
        if lo < hi and days[lo] < cutoff_day:
            # lo монотонно: первые элементы окна стареют первыми
            while lo < hi and days[lo] < cutoff_day:
                lo += 1
        win = hi - lo
        if win < cfg.min_window:
            results.append((item_id, None))
            continue
        sims = M[lo:hi] @ vec
        if win > k:
            top_idx = np.argpartition(sims, -k)[-k:]
        else:
            top_idx = np.arange(win)
        w = np.power(0.5, (day - days[lo:hi][top_idx]) / cfg.decay_half_life_days)
        s = sims[top_idx]
        tw = w.sum()
        mean_sim = float((s * w).sum() / tw) if tw > 0 else float(s.mean())
        results.append((item_id, 1.0 - mean_sim))
    return results


def trailing_percentile(
    results: List[Tuple[int, Optional[float]]], corpus: List[Tuple], days: int = 30
) -> List[Tuple[int, float, float]]:
    """Перцентиль новизны внутри trailing-окна (ТЗ 3.5.3) — устойчивый к дрейфу порог.
    Векторная реализация на предвыделенных массивах."""
    N = len(results)
    vals = np.zeros(N)
    days_arr = np.zeros(N)
    valid_mask = np.zeros(N, dtype=bool)
    for i, ((dt, _, _), (_, nov)) in enumerate(zip(corpus, results)):
        if nov is not None:
            vals[i] = nov
            days_arr[i] = dt.timestamp() / 86400.0
            valid_mask[i] = True
    out: List[Tuple[int, float, float]] = []
    lo = 0
    for i, ((dt, item_id, _), (_, nov)) in enumerate(zip(corpus, results)):
        if nov is None:
            out.append((item_id, 0.0, 0.0))
            continue
        day = days_arr[i]
        while lo < i and days_arr[lo] < day - days:
            lo += 1
        lo_eff = lo
        # пропускаем невалидные в начале (novelty None)
        while lo_eff < i and not valid_mask[lo_eff]:
            lo_eff += 1
        window_vals = vals[lo_eff:i][valid_mask[lo_eff:i]]
        if len(window_vals) >= 50:
            pct = float((window_vals < nov).mean())
        else:
            pct = 0.0
        out.append((item_id, nov, pct))
    return out


def store(conn: sqlite3.Connection, results: List[Tuple[int, Optional[float]]]) -> int:
    conn.executemany(
        "UPDATE items SET novelty = ? WHERE id = ?",
        [(nov, item_id) for item_id, nov in results],
    )
    conn.commit()
    return sum(1 for _, nov in results if nov is not None)
