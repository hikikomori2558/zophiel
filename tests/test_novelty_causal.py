"""Юнит-тесты каузальной формулы новизны (zophiel/novelty.py historical_pass):
проверяют МАТЕМАТИКУ на игрушечном корпусе с известными ответами — чтобы
результат был верифицированным, а не «похоже работает».
"""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from zophiel.novelty import NoveltyConfig, historical_pass  # noqa: E402

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)


def v(x, y, z=0.0):
    a = np.array([x, y, z], dtype=np.float32)
    return a / np.linalg.norm(a)


def corpus(items):
    return [(T0 + timedelta(days=d), i, vec) for i, (d, vec) in enumerate(items)]


CFG = NoveltyConfig(top_k=2, window_days=30, min_window=2, decay_half_life_days=45.0)
CFG1 = NoveltyConfig(top_k=1, window_days=30, min_window=2, decay_half_life_days=45.0)  # k=1: изоляция топ-соседа


def test_identical_recent_item_low_novelty():
    # при k=1: топ-сосед идентичен -> mean_sim=1 -> новизна ~0
    c = corpus([(0, v(1, 0)), (1, v(1, 0)), (2, v(0, 1)), (3, v(0, 1)),
                (4, v(0, 1))])
    res = dict(historical_pass(c, CFG1))
    assert res[4] is not None and res[4] < 0.05


def test_orthogonal_item_high_novelty():
    c = corpus([(0, v(1, 0)), (1, v(1, 0)), (2, v(0, 1)), (3, v(0, 1)),
                (4, v(0, 0, 1))])
    res = dict(historical_pass(c, CFG))
    # item строго перпендикулярен окну -> top-k sims = 0 -> новизна = 1.0
    assert abs(res[4] - 1.0) < 1e-6


def test_causality_no_future_leak():
    c = corpus([(0, v(1, 0)), (1, v(1, 0)), (2, v(0, 1)), (3, v(0, 1)),
                (4, v(0, 0, 1)), (5, v(0, 0, 1))])
    res_a = dict(historical_pass(c, CFG))
    # добавим БудУЩЕЕ после item 4 — его новизна не должна измениться
    c2 = c + [(T0 + timedelta(days=6), 99, v(1, 1)), (T0 + timedelta(days=7), 98, v(1, 1))]
    res_b = dict(historical_pass(c2, CFG))
    assert abs(res_a[4] - res_b[4]) < 1e-9, "утечка из будущего в новизну"


def test_min_window_returns_none():
    c = corpus([(0, v(1, 0)), (1, v(0, 1))])  # окно < min_window
    res = dict(historical_pass(c, CFG))
    assert all(nov is None for nov in res.values())


def test_old_items_age_out_of_window():
    # похожий сосед на day-10, цель на day-42: окно 30д отсекает его,
    # в окне только перпендикуляры -> при k=1 новизна ~1
    c = corpus([(0, v(1, 0)), (10, v(1, 0)), (40, v(0, 1)), (41, v(0, 1)),
                (42, v(1, 0.001))])
    res = dict(historical_pass(c, CFG1))
    assert res[4] > 0.99
