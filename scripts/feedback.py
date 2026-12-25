#!/usr/bin/env python3
"""Feedback CLI (ТЗ 3.11): разметка items/алертов оператором + статистика для калибровки.

  python scripts/feedback.py mark <item_id> relevant|noise|false_novelty
  python scripts/feedback.py mark-alert <alert_id> confirmed|dismissed
  python scripts/feedback.py unmark <item_id>
  python scripts/feedback.py stats
  python scripts/feedback.py worst [--n 15]      # топ-items, помеченных как шум, по новизне
  python scripts/feedback.py alerts [--n 15]     # свежие алерты + готовые команды разметки
"""

import argparse
import sys

from common import ROOT  # noqa: F401

from zophiel.collector.base import utcnow
from zophiel.db import connect

LABELS = {"relevant", "noise", "false_novelty"}
ALERT_LABELS = {"confirmed": "confirmed", "dismissed": "dismissed"}


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("mark")
    m.add_argument("item_id", type=int)
    m.add_argument("label", choices=sorted(LABELS))
    a = sub.add_parser("mark-alert")
    a.add_argument("alert_id", type=int)
    a.add_argument("label", choices=sorted(ALERT_LABELS))
    u = sub.add_parser("unmark")
    u.add_argument("item_id", type=int)
    sub.add_parser("stats")
    w = sub.add_parser("worst")
    w.add_argument("--n", type=int, default=15)
    al = sub.add_parser("alerts")
    al.add_argument("--n", type=int, default=15)
    args = ap.parse_args()

    conn = connect()
    try:
        if args.cmd == "mark":
            conn.execute(
                "DELETE FROM feedback WHERE item_id = ?", (args.item_id,))
            conn.execute(
                "INSERT INTO feedback (item_id, label, created_at) VALUES (?, ?, ?)",
                (args.item_id, args.label, utcnow()))
            conn.commit()
            print(f"item {args.item_id}: {args.label}")
        elif args.cmd == "mark-alert":
            conn.execute("UPDATE alerts SET status = ? WHERE id = ?",
                         (ALERT_LABELS[args.label], args.alert_id))
            conn.commit()
            print(f"alert {args.alert_id}: {args.label}")
        elif args.cmd == "unmark":
            conn.execute("DELETE FROM feedback WHERE item_id = ?", (args.item_id,))
            conn.commit()
            print(f"item {args.item_id}: разметка снята")
        elif args.cmd == "stats":
            for r in conn.execute(
                    "SELECT label, COUNT(*) n FROM feedback GROUP BY label"):
                print(f"  {r['label']}: {r['n']}")
            for r in conn.execute(
                    "SELECT status, COUNT(*) n FROM alerts GROUP BY status"):
                print(f"  alerts {r['status']}: {r['n']}")
            # качество префильтра/новизны по разметке (ТЗ, критерий приёмки 5)
            rel = conn.execute(
                "SELECT COUNT(*) FROM feedback f JOIN items i ON i.id = f.item_id "
                "WHERE f.label='relevant' AND i.passed_prefilter=1").fetchone()[0]
            total_rel = conn.execute(
                "SELECT COUNT(*) FROM feedback WHERE label='relevant'").fetchone()[0]
            if total_rel:
                print(f"  полнота (relevant прошло префильтр): {rel}/{total_rel} "
                      f"= {rel / total_rel:.0%} (цель ТЗ >= 70%)")
        elif args.cmd == "alerts":
            print("Свежие алерты (разметь за минуту):")
            for r in conn.execute(
                    """SELECT id, created_at, source_type, status,
                              substr(title,1,72) t FROM alerts
                       ORDER BY id DESC LIMIT ?""", (args.n,)):
                mark = ("OK  " if r["status"] == "confirmed"
                        else "NO  " if r["status"] == "dismissed" else "    ")
                print(f"  #{r['id']:<3} {mark} {r['created_at'][:16]} "
                      f"{r['source_type']:<13} {r['t']}")
            print("\nКоманды:")
            print("  python scripts/feedback.py mark-alert <ID> confirmed   # полезный")
            print("  python scripts/feedback.py mark-alert <ID> dismissed   # шум")
        elif args.cmd == "worst":
            for r in conn.execute(
                    """SELECT f.item_id, f.label, i.novelty, substr(i.title,1,70) t
                       FROM feedback f JOIN items i ON i.id = f.item_id
                       WHERE f.label IN ('noise','false_novelty')
                       ORDER BY i.novelty DESC LIMIT ?""", (args.n,)):
                print(f"  [{r['label']:<14}] nov={r['novelty']:.3f} #{r['item_id']} {r['t']}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
