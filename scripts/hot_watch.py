#!/usr/bin/env python3
"""Hot-watch: быстрый цикл (30 мин) слияния веток + оперативные досье-пакеты.

Триггеры пакета (любой):
  kev_new   — CVE, упоминавшийся в корпусе (radar), добавлен в KEV за последние N дней;
  epss_jump — EPSS такого CVE подскочил на >= 0.2 за сутки;
  tf_wave   — семейство ThreatFox дало >= tf_family_min свежих IOC за сутки.

Каждый триггер -> досье-каталог + zip в outbox/ + попытка доставки (Telegram/e-mail,
см. settings.yaml -> notification; без токенов — остаётся в outbox). Дедуп: один
subject-пакет не чаще раза в 3 дня (таблица alerts, source_type='hot_incident').
"""

import argparse
import json

from common import ROOT  # noqa: F401

from zophiel import config
from zophiel.collector.base import utcnow
from zophiel.db import connect, init_db
from zophiel.incident import build_cve_incident, ensure_templates


def hot_cves(conn) -> dict:
    inc = config.settings().get("incidents", {})
    win = int(inc.get("kev_window_days", 3))
    jump = float(inc.get("epss_jump", 0.2))
    out = {}
    rows = conn.execute(
        f"""SELECT f.cve, f.kev_date, f.epss_delta FROM cve_facts f
            WHERE (f.kev_date >= date('now', '-{win} days')
                   OR (f.epss_delta IS NOT NULL AND f.epss_delta >= {jump}))
              AND f.cve IN (SELECT DISTINCT cve FROM enrichment WHERE cve != '')"""
    ).fetchall()
    for r in rows:
        reasons = []
        if r["kev_date"]:
            reasons.append(f"KEV {r['kev_date']}")
        if r["epss_delta"] is not None and r["epss_delta"] >= jump:
            reasons.append(f"EPSS {r['epss_delta']:+.2f}")
        if reasons:
            out[r["cve"]] = " + ".join(reasons)
    return out


def tf_waves(conn) -> list:
    inc = config.settings().get("incidents", {})
    mn = float(inc.get("tf_family_min", 50))
    return [r["series"][3:] for r in conn.execute(
        "SELECT series, value FROM telemetry_series WHERE series LIKE 'tf.%' "
        "AND ts = date('now') AND value >= ?", (mn,))]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch", action="store_true", help="сначала обновить KEV/ThreatFox")
    ap.add_argument("--force-cve", help="принудительно собрать пакет по CVE (тест)")
    args = ap.parse_args()

    init_db()
    conn = connect()
    try:
        if args.fetch:
            import subprocess
            import sys

            for script in (["fetch_telemetry.py", "--what", "kev"],
                           ["fetch_telemetry.py", "--what", "threatfox"],
                           ["enrich_items.py"]):
                subprocess.run([sys.executable, str(ROOT / "scripts" / script[0]), *script[1:]],
                               cwd=str(ROOT), capture_output=True, text=True)

        ensure_templates()

        from zophiel import notify

        existing = {
            r["subject"] for r in conn.execute(
                "SELECT DISTINCT subject FROM alerts WHERE source_type = 'hot_incident' "
                "AND created_at >= datetime('now', '-3 days')")
        }

        triggers = {}
        if args.force_cve:
            triggers[args.force_cve] = "принудительный тест"
        else:
            triggers = hot_cves(conn)

        waves = tf_waves(conn)
        if waves:
            print(f"TF-волны (>=порог): {', '.join(waves)}")

        built = []
        for cve, reason in sorted(triggers.items()):
            subject = f"incident:{cve}"
            if subject in existing:
                continue
            zip_path = build_cve_incident(conn, cve, reason)
            if not zip_path:
                continue
            summary = (f"🔥 ZOPHIEL HOT: {cve} — {reason}. "
                       f"Пакет: {zip_path.name} (REPORT + nuclei + IOC).")
            results = notify.deliver(summary, f"[Zophiel] {cve}: активная эксплуатация",
                                     zip_path)
            conn.execute(
                "INSERT INTO alerts (created_at, source_type, subject, severity, title, body, "
                "status, meta) VALUES (?, 'hot_incident', ?, 'high', ?, ?, 'new', ?)",
                (utcnow(), subject, f"ОПЕРАТИВНЫЙ ПАКЕТ {cve}",
                 f"Триггер: {reason}. Пакет: {zip_path}",
                 json.dumps({"zip": str(zip_path), "reason": reason,
                             "delivery": results})),
            )
            conn.commit()
            built.append((cve, results))

        if not built and not triggers:
            print("Горячих триггеров нет")
        for cve, res in built:
            print(f"  ПАКЕТ {cve}: доставка: {res}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
