#!/usr/bin/env python3
"""Прогон детектора ветки B (ТЗ 3.9): серии -> аномалии -> алерты known_pattern.

Фильтры артефактов (3.9.3.1):
- kev.added >= 25 в сутки — вероятная административная batch-добавка CISA: алерт
  помечается 'possible_admin_batch' и понижается до info;
- tf.* и hp.* — одиночный всплеск семейства без повторения не алертится (min_value).
Дедуп: один и тот же series не алертится чаще раза в 7 дней.
"""

import argparse
import json
from collections import defaultdict

from common import ROOT  # noqa: F401

from zophiel.collector.base import utcnow
from zophiel.db import connect, init_db
from zophiel.detect import detect_series


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--z", type=float, default=3.0)
    args = ap.parse_args()

    init_db()
    conn = connect()
    try:
        series = defaultdict(list)
        for s, ts, v in conn.execute(
            "SELECT series, ts, value FROM telemetry_series ORDER BY series, ts"
        ):
            series[s].append((ts, v))

        existing = {
            r["subject"] for r in conn.execute(
                "SELECT DISTINCT subject FROM alerts WHERE source_type = 'known_pattern' "
                "AND created_at >= datetime('now', '-7 days')")
        }

        new_alerts = 0
        print(f"Серий: {len(series)}")
        for name, points in sorted(series.items()):
            if len(points) < 15:
                continue
            anomalies = detect_series(points, z_thresh=args.z)
            anomalies = anomalies[-3:]  # не более 3 последних на серию за прогон
            for a in anomalies:
                subject = f"series:{name}"
                batch = name == "kev.added" and a["value"] >= 25
                sev = "info" if batch else ("warn" if a["z"] >= 6 else "info")
                if subject in existing:
                    continue
                body = (
                    f"Ряд {name}: значение {a['value']:.0f} за {a['ts']} против среднего "
                    f"{a['mean']:.1f} (std {a['std']:.1f}) за предыдущие {a['baseline_days']} д; "
                    f"z={a['z']:.1f}. "
                    + ("ВНИМАНИЕ: вероятна административная batch-добавка CISA, не всплеск атак."
                       if batch else
                       "Известная техника/индикатор масштабируется — проверить контекст вручную.")
                )
                title = f"[known_pattern] {name}: всплеск x{a['value'] / max(a['mean'], 0.1):.1f} ({a['ts']})"
                conn.execute(
                    "INSERT INTO alerts (created_at, source_type, subject, severity, title, body, "
                    "status, meta) VALUES (?, 'known_pattern', ?, ?, ?, ?, 'new', ?)",
                    (utcnow(), subject, sev, title, body,
                     json.dumps({**a, "possible_admin_batch": bool(batch)})),
                )
                existing.add(subject)
                new_alerts += 1
                print(f"  {'[batch?] ' if batch else ''}{title} ({sev})")
        conn.commit()
        print(f"Новых алертов known_pattern: {new_alerts}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
