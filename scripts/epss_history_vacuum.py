#!/usr/bin/env python3
"""Вакуум истории EPSS: ежедневные дампы FIRST/empiricalsecurity за N дней.
Складывает (cve, day, epss) в /opt/zophiel/data/epss_history.db.
Идемпотентен: существующие дни пропускает. Запускать кроном ежедневно."""
import argparse
import csv
import gzip
import io
import sqlite3
import sys
import time
import urllib.request
from datetime import date, timedelta

DB = "/opt/zophiel/data/epss_history.db"
URL = "https://epss.empiricalsecurity.com/epss_scores-{day}.csv.gz"


def init_db(conn):
    # WAL: читатели (обучение) не блокируются писателем
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("""CREATE TABLE IF NOT EXISTS epss (
        cve TEXT NOT NULL,
        day TEXT NOT NULL,
        epss REAL NOT NULL,
        PRIMARY KEY (cve, day)) WITHOUT ROWID""")
    conn.execute("""CREATE TABLE IF NOT EXISTS days (
        day TEXT PRIMARY KEY, rows_n INTEGER, fetched_at TEXT)""")


def fetch_day(day, conn, timeout=60):
    url = URL.format(day=day)
    req = urllib.request.Request(url, headers={"User-Agent": "zophiel/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            blob = r.read()
    except Exception as e:
        print(f"  {day}: SKIP ({e})", flush=True)
        return None
    rows = []
    with gzip.open(io.BytesIO(blob), "rt") as f:
        # формат: #model:...,#score_date:day, затем заголовок cve,epss,percentile
        started = False
        for rec in csv.reader(f):
            if not rec or rec[0].startswith("#"):
                continue
            if not started:
                if rec[0] == "cve":
                    started = True
                continue
            try:
                rows.append((rec[0], day, float(rec[1])))
            except (ValueError, IndexError):
                continue
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=365)
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    init_db(conn)
    have = {r[0] for r in conn.execute("SELECT day FROM days")}
    print(f"В базе уже {len(have)} дней", flush=True)

    today = date.today()
    todo = []
    for i in range(args.days):
        d = today - timedelta(days=i)
        if d.isoformat() not in have:
            todo.append(d.isoformat())
    print(f"К закачке: {len(todo)} дней", flush=True)

    ok = fail = 0
    t0 = time.time()
    for i, day in enumerate(todo):
        rows = fetch_day(day, conn)
        if rows is None:
            fail += 1
            continue
        conn.executemany("INSERT OR IGNORE INTO epss VALUES (?,?,?)", rows)
        conn.execute("INSERT OR REPLACE INTO days VALUES (?,?,?)",
                     (day, len(rows), time.strftime("%FT%TZ", time.gmtime())))
        conn.commit()
        ok += 1
        if (i + 1) % 10 == 0 or i == len(todo) - 1:
            el = time.time() - t0
            print(f"  {i+1}/{len(todo)} {day}: {len(rows)} строк "
                  f"[{el/60:.1f}м, {el/(i+1):.1f}с/день]", flush=True)

    n = conn.execute("SELECT COUNT(*) FROM epss").fetchone()[0]
    print(f"ГОТОВО: дней +{ok}, сбоев {fail}, всего строк {n}", flush=True)


if __name__ == "__main__":
    main()
