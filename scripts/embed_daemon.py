#!/usr/bin/env python3
"""Демон эмбеддинга: крутит embed_items.py, пока есть items без векторов.

Для «выжимания железа»: держит CPU занятым непрерывно, подхватывая данные,
которые параллельно докачивают бэкфиллы. Автоостановка: нет NULL-векторов
в течение 10 минут подряд, либо истёк --max-hours.
"""

import argparse
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "zophiel.db"


def null_count() -> int:
    conn = sqlite3.connect(str(DB))
    try:
        return conn.execute(
            "SELECT COUNT(*) FROM items WHERE vector IS NULL AND is_duplicate = 0"
        ).fetchone()[0]
    finally:
        conn.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-hours", type=float, default=3.0)
    ap.add_argument("--idle-minutes", type=float, default=10.0)
    args = ap.parse_args()

    deadline = time.time() + args.max_hours * 3600
    idle_since = None
    runs = 0
    print(f"embed daemon: max {args.max_hours}ч, idle-стоп {args.idle_minutes}мин")
    while time.time() < deadline:
        n = null_count()
        now = time.strftime("%H:%M:%S")
        if n == 0:
            if idle_since is None:
                idle_since = time.time()
                print(f"[{now}] NULL-векторов нет, ждём новые данные...")
            elif time.time() - idle_since > args.idle_minutes * 60:
                print(f"[{now}] тишина {args.idle_minutes}мин — останавливаюсь")
                return 0
            time.sleep(60)
            continue
        idle_since = None
        print(f"[{now}] NULL-векторов: {n}, запускаю проход")
        p = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "embed_items.py")],
            cwd=str(ROOT), capture_output=True, text=True,
        )
        runs += 1
        tail = (p.stdout or "").strip().splitlines()[-1:]
        print(f"[{now}] проход {runs} завершён ({p.returncode}): {tail}")
        time.sleep(5)
    print("достигнут лимит времени, остановка")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
