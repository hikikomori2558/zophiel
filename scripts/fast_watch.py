#!/usr/bin/env python3
"""Секундный контур: фиксация появления опасных артефактов в публичном доступе.

Принцип (запрос оператора): НЕ скачивать оружейные payload'ы — фиксировать точное
время и место появления. Каждый новый артефакт из Atom-лент GitHub записывается в
append-only журнал data/artifacts_ledger.jsonl:
  {published_at — время публикации у источника, first_seen — время нашей фиксации,
   detection_lag_s — наш лаг в секундах, place — репозиторий/URL, title, cves,
   danger — kev|radar|marker|none}

Сопоставление: CVE из артефакта -> KEV (critical, досье-пакет) / текстовый радар (warn);
маркеры оружия (rootkit/botnet source/ransomware builder/...) — флаг для любых items.

  python scripts/fast_watch.py             # один проход
  python scripts/fast_watch.py --loop 60   # цикл каждые 60с
"""

import argparse
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from common import ROOT  # noqa: F401

from zophiel import config
from zophiel.collector import save_raw
from zophiel.collector.base import utcnow
from zophiel.collector.net import build_client
from zophiel.collector import rss
from zophiel.db import connect, init_db, sync_sources
from zophiel.pipeline.dedup import upsert_item
from zophiel.pipeline.prefilter import Prefilter
from zophiel.textutil import truncate

LEDGER = ROOT / "data" / "artifacts_ledger.jsonl"

CVE_RE = re.compile(r"\bCVE-(\d{4})-(\d{4,7})\b", re.IGNORECASE)
WEAPON_MARKERS = re.compile(
    r"rootkit|bootkit|botnet (source|code|builder)|ransomware (source|builder|kit)|"
    r"worm.*source|keylogger (source|src)|infostealer|wiper|ddos (tool|bot|script)|"
    r"0day.*(exploit|poc) release|mass (scanner|exploiter)|auto.?exploit",
    re.IGNORECASE,
)


def extract_cves(title: str, body: str = ""):
    return {f"CVE-{y}-{n.upper()}" for y, n in CVE_RE.findall((title or "") + " " + (body or ""))}


def ledger_record(source_name: str, it, cves, danger: str, published_at) -> float:
    """Append-only строка журнала: время/место появления + лаг детекции в секундах."""
    now = utcnow()
    lag = None
    if published_at:
        try:
            pub = datetime.strptime(published_at[:19], "%Y-%m-%dT%H:%M:%S").replace(
                tzinfo=timezone.utc)
            lag = max(0.0, (datetime.now(timezone.utc) - pub).total_seconds())
        except ValueError:
            pass
    rec = {
        "published_at": published_at,          # время публикации у источника
        "first_seen": now,                     # время нашей фиксации
        "detection_lag_s": round(lag, 1) if lag is not None else None,
        "place": it.url_norm,                  # точное место появления
        "source": source_name,
        "title": (it.title or "")[:200],
        "cves": sorted(cves),
        "danger": danger,                      # kev | radar | marker | none
    }
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    with open(LEDGER, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return lag if lag is not None else -1.0


def iterate(conn, client, cfg, pf) -> dict:
    """Один проход секундного контура. Возвращает счётчики."""
    stats = {"new": 0, "hot": 0, "watch": 0}
    rows = conn.execute(
        "SELECT * FROM sources WHERE type = 'atom' AND enabled = 1").fetchall()
    from zophiel.incident import build_cve_incident
    from zophiel import notify

    radar = {r[0] for r in conn.execute(
        "SELECT DISTINCT cve FROM enrichment WHERE cve != ''")}
    existing_incidents = {
        r["subject"] for r in conn.execute(
            "SELECT DISTINCT subject FROM alerts WHERE source_type = 'hot_incident' "
            "AND created_at >= datetime('now', '-3 days')")
    }
    existing_incidents_kev = {
        r["subject"] for r in conn.execute(
            "SELECT DISTINCT subject FROM alerts WHERE source_type = 'hot_incident' "
            "AND title LIKE '%KEV+PoC%' AND created_at >= datetime('now', '-1 day')")
    }

    for row in rows:
        try:
            items, new_state = rss.fetch_items(row, client, cfg)
        except Exception as e:
            print(f"  ! {row['name']}: {type(e).__name__}: {e}")
            continue
        for it in items:
            it.body = truncate(it.body, 4000)
            it.raw_extra["raw_path"] = save_raw(row["name"], it)
            if upsert_item(conn, it, row, pf) != "new":
                continue
            conn.commit()
            stats["new"] += 1
            print(f"  + [{row['name']}] {(it.title or '')[:90]}")

            cves = extract_cves(it.title, it.body)
            has_marker = bool(WEAPON_MARKERS.search(it.title or ""))
            if not cves and not has_marker:
                continue  # рутина (chore/checksum) — не опасное, в журнал не идёт

            danger = "none"
            for cve in cves:
                fact = conn.execute(
                    "SELECT kev_date, epss FROM cve_facts WHERE cve = ?", (cve,)).fetchone()
                in_kev = bool(fact and fact["kev_date"])
                in_radar = cve in radar
                if in_kev:
                    danger = "kev"
                elif in_radar and danger != "kev":
                    danger = "radar"
                if not (in_kev or in_radar):
                    continue
                trigger = (f"{'КРИТИЧНО: PoC/эксплойт для KEV-CVE! ' if in_kev else ''}"
                           f"публичный артефакт: {(it.title or '')[:70]} | {it.url_norm}")
                subject = f"incident:{cve}"
                # дедуп: радар — 3 дня; KEV+PoC — 24ч (критично, но не три алерта в час)
                kev_recent = subject in existing_incidents_kev
                if subject in existing_incidents and in_radar and not in_kev:
                    continue
                if in_kev and kev_recent:
                    continue
                zip_path = build_cve_incident(conn, cve, trigger)
                if zip_path:
                    summary = (f"🚨 {'[KEV+PoC] ' if in_kev else ''}{cve}: "
                               f"{'эксплуатация подтверждена CISA И ' if in_kev else ''}"
                               f"в публичном доступе появился артефакт. "
                               f"Пакет: {zip_path.name}")
                    notify.deliver(summary, f"[Zophiel] {cve}: артефакт в открытом доступе",
                                   zip_path)
                    conn.execute(
                        "INSERT INTO alerts (created_at, source_type, subject, severity, title,"
                        " body, status, meta) VALUES (?, 'hot_incident', ?, ?, ?, ?, 'new', ?)",
                        (utcnow(), subject, "critical" if in_kev else "warn",
                         f"[{'KEV+PoC' if in_kev else 'PoC'}] {cve}",
                         trigger, json.dumps({"zip": str(zip_path), "artifact": it.url_norm,
                                              "artifact_title": it.title})),
                    )
                    conn.commit()
                    stats["hot"] += 1
                    print(f"  🔥 HOT {cve}: {'KEV+PoC' if in_kev else 'PoC для радар-CVE'}"
                          f" -> {zip_path.name}")

            if has_marker and danger == "none":
                danger = "marker"
            if has_marker:
                conn.execute(
                    "INSERT INTO alerts (created_at, source_type, subject, severity, title, body,"
                     " status, meta) VALUES (?, 'artifact_watch', ?, 'info', ?, ?, 'new', ?)",
                    (utcnow(), f"artifact:{it.guid[:120]}", f"[weapon-marker] {(it.title or '')[:90]}",
                     f"Маркер опасного артефакта в публичном источнике: {it.url_norm}",
                     json.dumps({"url": it.url_norm})),
                )
                conn.commit()
                stats["watch"] += 1
                print(f"  ⚠ weapon-marker: {(it.title or '')[:80]}")

            # фиксация времени и места появления (без скачивания payload'ов)
            lag = ledger_record(row["name"], it, cves, danger, it.published_at)
            if danger in ("kev", "radar", "marker"):
                print(f"  [ledger {danger}] lag={lag:.0f}s place={it.url_norm[:80]}")

        if new_state:
            import json as _json

            meta = _json.loads(row["meta"] or "{}")
            meta.update(new_state)
            conn.execute("UPDATE sources SET meta = ?, etag = ?, last_modified = ?, "
                         "last_success_at = ?, last_status = 'ok' WHERE id = ?",
                         (_json.dumps(meta), new_state.get("etag", row["etag"]),
                          new_state.get("last_modified", row["last_modified"]),
                          utcnow(), row["id"]))
            conn.commit()
    return stats


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--loop", type=int, default=0, help="интервал цикла в секундах")
    args = ap.parse_args()

    init_db()
    conn = connect()
    try:
        cfg = config.settings()
        pf = Prefilter(config.load_keywords())
        sync_sources(conn, config.load_sources())
        with build_client(cfg) as client:
            while True:
                t0 = time.time()
                try:
                    stats = iterate(conn, client, cfg, pf)
                    if stats["new"] or stats["hot"] or stats["watch"]:
                        print(f"[{utcnow()[11:19]}] new={stats['new']} hot={stats['hot']} "
                              f"watch={stats['watch']}")
                except Exception as e:
                    print(f"iterate error: {type(e).__name__}: {e}")
                if not args.loop:
                    return 0
                time.sleep(max(5, args.loop - (time.time() - t0)))
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
