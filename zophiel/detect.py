"""Детектор аномалий ветки B (ТЗ 3.9.3): z-score по скользящему окну, без ML.

EWMA-вариант сознательно не нужен: на суточных рядах KEV/EPSS/TF z-score по окну 30-90д
даёт тот же сигнал парой строк. Фильтры артефактов (3.9.3.1) применяет вызывающий.
"""

from __future__ import annotations

from typing import Dict, List, Optional

import numpy as np


def detect_series(
    points: List[tuple],
    *,
    window: int = 30,
    z_thresh: float = 3.0,
    min_value: float = 1.0,
    min_points: int = 15,
    min_std: float = 0.5,
) -> List[dict]:
    """points: [(ts, value), ...] отсортировано по ts. Аномалия — только ВВЕРХ.

    Возвращает [{'ts','value','mean','std','z','baseline_days'}, ...]"""
    if len(points) < min_points:
        return []
    vals = np.array([v for _, v in points], dtype=float)
    out: List[dict] = []
    for i, (ts, v) in enumerate(points):
        if v < min_value:
            continue
        lo = max(0, i - window)
        base = vals[lo:i]
        if len(base) < min_points // 2:
            continue
        std = max(float(base.std()), min_std)
        mean = float(base.mean())
        z = (v - mean) / std
        if z >= z_thresh:
            out.append({
                "ts": ts, "value": float(v), "mean": mean, "std": std,
                "z": float(z), "baseline_days": len(base),
            })
    return out
