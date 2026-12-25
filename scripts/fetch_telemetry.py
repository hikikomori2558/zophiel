#!/usr/bin/env python3
"""Сбор телеметрии ветки B (ТЗ 3.8/3.9): KEV, EPSS, ThreatFox -> cve_facts + telemetry_series.

  python scripts/fetch_telemetry.py --what all     # kev+threatfox каждый прогон, epss раз в сутки
  python scripts/fetch_telemetry.py --what kev
"""

import argparse
import gzip
import json
from collections import Counter
from pathlib import Path

from common import ROOT  # noqa: F401

from zophiel import config
from zophiel.collector.base import utcnow
from zophiel.collector.net import build_client, fetch_url
from zophiel.db import connect, init_db
from zophiel.telemetry import EPSS_URL, KEV_URL, TF_URL, epss_pages, kev_daily_counts, parse_kev, parse_threatfox

DATA = ROOT / "data"


def fetch_kev(conn, client, today: str) -> None:
    resp = fetch_url(client, KEV_URL, accept=(200,))
    kev_dir = DATA / "kev"
    kev_dir.mkdir(parents=True, exist_ok=True)
    (kev_dir / f"kev-{today}.json").write_bytes(resp.content)
    vulns = parse_kev(resp.content)
    counts = kev_daily_counts(vulns)
    n = 0
    for day, cnt in counts.items():
        conn.execute(
            "INSERT INTO telemetry_series (series, ts, value, meta) VALUES ('kev.added', ?, ?, NULL) "
            "ON CONFLICT(series, ts) DO UPDATE SET value = excluded.value",
            (day, float(cnt)),
        )
        n += 1
    for v in vulns:
        conn.execute(
            """INSERT INTO cve_facts (cve, kev_date, kev_desc, updated_at) VALUES (?, ?, ?, ?)
               ON CONFLICT(cve) DO UPDATE SET kev_date = excluded.kev_date,
                 kev_desc = excluded.kev_desc, updated_at = excluded.updated_at""",
            (v["cveID"], v["dateAdded"][:10],
             f"{v.get('vendorProject', '')} {v.get('product', '')}".strip()[:200], utcnow()),
        )
    conn.commit()
    print(f"KEV: {len(vulns)} CVE, {n} суточных значений kev.added "
          f"(последний день {max(counts) if counts else '—'})")


def fetch_epss(conn, client, today: str) -> None:
    tmp = DATA / "epss" / f"epss-{today}.jsonl.gz.part"
    done = DATA / "epss" / f"epss-{today}.jsonl.gz"
    if done.exists():
        print(f"EPSS: снапшот {today} уже есть, пропускаю")
        return
    tmp.parent.mkdir(parents=True, exist_ok=True)

    # resume: сколько строк уже дописано в .part
    start_offset = 0
    if tmp.exists():
        import gzip as _g

        with _g.open(tmp, "rt") as f:
            start_offset = sum(1 for _ in f)
        print(f"EPSS: resume с offset {start_offset}")

    prev = {r[0]: r[1] for r in conn.execute(
        "SELECT cve, epss FROM cve_facts WHERE epss IS NOT NULL")}
    watch = {r[0] for r in conn.execute(
        "SELECT DISTINCT cve FROM enrichment ORDER BY checked_at DESC LIMIT 3000")}

    n = movers = 0
    with gzip.open(tmp, "at") as f:
        for row in epss_pages(client, start_offset=start_offset):
            cve, epss = row.get("cve"), float(row.get("epss") or 0)
            f.write(json.dumps(row) + "\n")
            delta = epss - prev.get(cve, epss) if cve in prev else None
            conn.execute(
                """INSERT INTO cve_facts (cve, epss, epss_prev, epss_delta, updated_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(cve) DO UPDATE SET epss_prev = excluded.epss,
                     epss = excluded.epss, epss_delta = excluded.epss_delta,
                     updated_at = excluded.updated_at""",
                (cve, epss, prev.get(cve), delta, utcnow()),
            )
            if cve in watch:
                conn.execute(
                    "INSERT INTO telemetry_series (series, ts, value, meta) VALUES (?, ?, ?, NULL) "
                    "ON CONFLICT(series, ts) DO UPDATE SET value = excluded.value",
                    (f"epss.{cve}", today, epss),
                )
            if delta is not None and delta >= 0.1:
                movers += 1
            n += 1
            if n % 50000 == 0:
                conn.commit()
    conn.commit()
    tmp.rename(done)
    print(f"EPSS: +{n} CVE (с offset {start_offset}), скачков >= 0.1: {movers}, "
          f"watchlist-серий: {len(watch)}")


def fetch_threatfox(conn, client, today: str) -> None:
    try:
        resp = fetch_url(client, TF_URL, accept=(200,), retries=2)
        fams = parse_threatfox(resp.content, today)
    except Exception as e:
        print(f"ThreatFox: недоступен ({e}) — пропускаю")
        return
    total = sum(fams.values())
    for fam, cnt in fams.items():
        conn.execute(
            "INSERT INTO telemetry_series (series, ts, value, meta) VALUES (?, ?, ?, NULL) "
            "ON CONFLICT(series, ts) DO UPDATE SET value = excluded.value",
            (f"tf.{fam}", today, float(cnt)),
        )
    conn.commit()
    print(f"ThreatFox: {total} свежих IOC по {len(fams)} семействам (top: "
          f"{', '.join(f'{k}={v}' for k, v in fams.most_common(3))})")


def epss_daily_series(conn, today: str) -> None:
    """Ежедневные агрегаты EPSS в telemetry_series — данные для честного
    ретро-теста ветки B (scheduled 15.11). Пишутся независимо от того, был ли
    сегодня полный проход снапшота (идемпотентно, ON CONFLICT update)."""
    row = conn.execute(
        """SELECT COUNT(*) FILTER (WHERE epss >= 0.5) ge5,
                  COUNT(*) FILTER (WHERE epss_delta IS NOT NULL AND epss_delta >= 0.2) jump,
                  COUNT(*) n,
                  AVG(epss) mean_all
           FROM cve_facts WHERE epss IS NOT NULL""").fetchone()
    top = conn.execute(
        "SELECT AVG(epss) m FROM (SELECT epss FROM cve_facts "
        "WHERE epss IS NOT NULL ORDER BY epss DESC LIMIT 1000)").fetchone()["m"]
    series = {
        "epss.count_ge05": float(row["ge5"] or 0),
        "epss.jumpers_ge02": float(row["jump"] or 0),
        "epss.mean_top1000": float(top or 0),
        "epss.mean_all": float(row["mean_all"] or 0),
        "epss.covered": float(row["n"] or 0),
    }
    for name, val in series.items():
        conn.execute(
            "INSERT INTO telemetry_series (series, ts, value, meta) VALUES (?, ?, ?, NULL) "
            "ON CONFLICT(series, ts) DO UPDATE SET value = excluded.value",
            (name, today, val),
        )
    conn.commit()
    print(f"EPSS-агрегаты за {today}: ge0.5={row['ge5']}, скачков>=0.2={row['jump']}, "
          f"mean_top1000={top:.4f}" if top is not None else f"EPSS-агрегаты: нет данных")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--what", default="all", choices=["all", "kev", "epss", "threatfox"])
    args = ap.parse_args()

    init_db()
    conn = connect()
    today = utcnow()[:10]
    try:
        with build_client(config.settings()) as client:
            if args.what in ("all", "kev"):
                fetch_kev(conn, client, today)
            if args.what in ("all", "threatfox"):
                fetch_threatfox(conn, client, today)
            if args.what in ("all", "epss"):
                fetch_epss(conn, client, today)
                epss_daily_series(conn, today)
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
