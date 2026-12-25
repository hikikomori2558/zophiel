#!/usr/bin/env python3
"""Утренний дайджест (для владельца): одной страницей — что случилось за ночь/сутки.

  python scripts/morning_digest.py [--write docs/morning_digest.md] [--hours 24]
"""

import argparse
from datetime import datetime, timedelta, timezone

from common import ROOT  # noqa: F401


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", default="docs/morning_digest.md")
    ap.add_argument("--hours", type=int, default=24)
    args = ap.parse_args()

    import sqlite3

    from zophiel import config

    conn = sqlite3.connect(config.db_path(), timeout=60)
    conn.row_factory = sqlite3.Row
    since = (datetime.now(timezone.utc) - timedelta(hours=args.hours)) \
        .strftime("%Y-%m-%dT%H:%M:%SZ")

    items_new = conn.execute(
        "SELECT COUNT(*) FROM items WHERE fetched_at >= ?", (since,)).fetchone()[0]
    kev_new = conn.execute(
        "SELECT COUNT(*) FROM cve_facts WHERE kev_date >= ?",
        (since[:10],)).fetchone()[0]
    epss_hot = conn.execute(
        "SELECT COUNT(*) FROM cve_facts WHERE epss >= 0.5").fetchone()[0]
    src_err = [r["name"] for r in conn.execute(
        "SELECT name FROM sources WHERE enabled=1 AND last_status LIKE 'error%'")]
    stages_fail = [r["stage"] for r in conn.execute(
        "SELECT DISTINCT stage FROM run_metrics WHERE started_at >= ? AND errors > 0",
        (since,))]
    new_alerts = list(conn.execute(
        "SELECT id, created_at, source_type, severity, status, title FROM alerts "
        "WHERE created_at >= ? AND status != 'dismissed' ORDER BY id", (since,)))
    pending_fb = list(conn.execute(
        "SELECT id, status, title FROM alerts WHERE status = 'new' "
        "AND source_type = 'text' ORDER BY id DESC LIMIT 10"))
    hot_pkg = conn.execute(
        "SELECT COUNT(*) FROM alerts WHERE source_type='hot_incident' "
        "AND created_at >= ?", (since,)).fetchone()[0]

    now_s = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    L = [f"# Утренний дайджест Zophiel — {now_s} (окно {args.hours}ч)", "",
         "## Показатели",
         f"- Новых items: **{items_new}**; новых KEV за сутки: **{kev_new}**; "
         f"CVE с EPSS>=0.5 в базе: {epss_hot}",
         f"- Горячих досье-пакетов: {hot_pkg} (outbox/)",
         f"- Источники с ошибками: {', '.join(src_err) if src_err else 'нет'}",
         f"- Стадии с ошибками: {', '.join(stages_fail) if stages_fail else 'нет'}", "",
         "## Новые алерты"]
    if new_alerts:
        for a in new_alerts:
            L.append(f"- `#{a['id']}` [{a['source_type']}/{a['severity']}] "
                     f"{a['title'][:90]}")
    else:
        L.append("- нет")
    L += ["", "## Ждут вашей разметки (минута времени)",
          "```bash",
          "python scripts/feedback.py alerts   # список",
          "python scripts/feedback.py mark-alert <ID> confirmed   # полезный",
          "python scripts/feedback.py mark-alert <ID> dismissed   # шум",
          "```", ""]
    if pending_fb:
        for a in pending_fb:
            L.append(f"- `#{a['id']}` {a['title'][:90]}")
    tail = list(conn.execute(
        "SELECT stage, items_new, finished_at FROM run_metrics "
        "WHERE started_at >= ? ORDER BY id DESC LIMIT 6", (since,)))
    L += ["", "## Последние стадии конвейера"]
    for r in tail:
        L.append(f"- {r['finished_at'] or '…'} {r['stage']} (new={r['items_new']})")

    out = "\n".join(L)
    print(out[:1500])
    if args.write:
        p = ROOT / args.write
        p.write_text(out, encoding="utf-8")
        print(f"\n→ {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
