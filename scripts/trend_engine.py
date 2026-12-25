#!/usr/bin/env python3
"""Трендовый движок ТЗ 3.7: недельные снапшоты по attack_class + momentum.

Классы — предсказания локального классификатора (models/registry.json, лучший по val_f1).
Снапшоты пишутся в trend_snapshots (week, class); momentum = прирост последних 2 недель
к предыдущим 2 (ТЗ 3.7.2) с порогом объёма (анти-шум на малых счётах).
Кандидат в формирующуюся угрозу (3.7.3): объём >= min_week AND momentum >= x1.5.

  python scripts/trend_engine.py [--weeks 26]
"""

import argparse
from collections import defaultdict
from datetime import datetime, timezone

import numpy as np

from common import ROOT  # noqa: F401

from zophiel.collector.base import utcnow
from zophiel.db import connect, init_db


def iso_week(d: str) -> str:
    dt = datetime.strptime(d[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    y, w, _ = dt.isocalendar()
    return f"{y}-W{w:02d}"


def week_key_minus(week: str, n: int) -> str:
    y, w = int(week[:4]), int(week[6:])
    for _ in range(n):
        w -= 1
        if w == 0:
            y -= 1
            w = datetime(y, 12, 28).isocalendar()[1]
    return f"{y}-W{w:02d}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--weeks", type=int, default=26)
    ap.add_argument("--min-week", type=int, default=10)
    ap.add_argument("--momentum", type=float, default=1.5)
    args = ap.parse_args()

    init_db()
    conn = connect()
    try:
        from zophiel.classify import load_classifier, predict_batch

        model, meta = load_classifier()
        print(f"Классификатор v{meta['version']} (val_f1={meta['val_f1']})")

        rows = conn.execute(
            """SELECT i.id, substr(i.published_at,1,10) d, i.novelty, i.vector
               FROM items i
               WHERE i.vector IS NOT NULL AND i.is_duplicate = 0
                 AND i.passed_prefilter = 1 AND i.published_at IS NOT NULL"""
        ).fetchall()
        print(f"Items: {len(rows)}")

        ids = [r["id"] for r in rows]
        weeks = [iso_week(r["d"]) for r in rows]
        X = np.zeros((len(rows), 384), dtype=np.float32)
        nov = np.zeros(len(rows))
        for i, r in enumerate(rows):
            v = np.frombuffer(r["vector"], dtype=np.float16).astype(np.float32)
            n = np.linalg.norm(v)
            X[i] = v / n if n > 0 else v
            nov[i] = r["novelty"] or 0.0

        labels, conf = predict_batch(model, X)
        print(f"Предсказания готовы")

        # недельные снапшоты по классам
        counts = defaultdict(lambda: defaultdict(int))
        novs = defaultdict(lambda: defaultdict(list))
        for lab, wk, nv in zip(labels, weeks, nov):
            counts[lab][wk] += 1
            novs[lab][wk].append(nv)

        cutoff = week_key_minus(max(weeks), args.weeks)
        for lab, by_week in counts.items():
            for wk, n in by_week.items():
                if wk < cutoff:
                    continue
                conn.execute(
                    """INSERT INTO trend_snapshots (week, attack_class, items_count,
                         novelty_avg, meta) VALUES (?, ?, ?, ?, NULL)
                       ON CONFLICT(week, attack_class) DO UPDATE SET
                         items_count = excluded.items_count,
                         novelty_avg = excluded.novelty_avg""",
                    (wk, lab, n,
                     float(np.mean(novs[lab][wk])) if novs[lab][wk] else None),
                )
        conn.commit()
        print(f"Снапшотов записано: {sum(len(v) for v in counts.values())}")

        # momentum: две последние ПОЛНЫЕ недели против двух предыдущих
        # (текущая неполная неделя занижала бы прирост)
        current_week = iso_week(utcnow()[:10])
        last_week = max(weeks)
        if last_week == current_week:
            last_week = week_key_minus(last_week, 1)
        w1, w2 = last_week, week_key_minus(last_week, 1)
        w3, w4 = week_key_minus(last_week, 2), week_key_minus(last_week, 3)

        existing = {
            r["subject"] for r in conn.execute(
                "SELECT DISTINCT subject FROM alerts WHERE source_type = 'text' "
                "AND subject LIKE 'class:%' AND created_at >= datetime('now', '-7 days')")
        }

        print(f"\n== Momentum (посл. полные: {w2}..{w1} против пред.: {w4}..{w3}) ==")
        new_alerts = 0
        for lab in sorted(counts):
            last2 = counts[lab].get(w1, 0) + counts[lab].get(w2, 0)
            prev2 = counts[lab].get(w3, 0) + counts[lab].get(w4, 0)
            per_week = last2 / 2
            if per_week < args.min_week:
                continue
            mom = last2 / max(prev2, 1e-9)
            nov_avg = float(np.mean(novs[lab][w1] + novs[lab][w2])) if (novs[lab][w1] or novs[lab][w2]) else 0
            print(f"  {lab:<22} {per_week:6.1f}/нед momentum x{mom:.2f} новизна {nov_avg:.3f}")
            if mom >= args.momentum and nov_avg >= 0.2:
                subject = f"class:{lab}"
                if subject in existing:
                    continue
                conn.execute(
                    "INSERT INTO alerts (created_at, source_type, subject, severity, title, "
                    "body, status, meta) VALUES (?, 'text', ?, 'warn', ?, ?, 'new', ?)",
                    (utcnow(), subject,
                     f"[class] {lab}: рост внимания x{mom:.1f}",
                     f"Класс {lab}: {per_week:.0f} items/нед за последние 2 недели против "
                     f"{prev2 / 2:.0f}/нед за предыдущие 2 (momentum x{mom:.1f}); средняя "
                     f"новизна {nov_avg:.3f} (не затухает — ТЗ 3.7.3). Кандидат в формирующуюся "
                     f"массовую угрозу.",
                     '{"momentum": %s, "per_week": %s}' % (round(mom, 2), round(per_week, 1))),
                )
                new_alerts += 1
                print(f"    -> АЛЕРТ (formирующийся класс)")
        conn.commit()
        print(f"Новых class-алертов: {new_alerts}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
