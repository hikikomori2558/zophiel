#!/usr/bin/env python3
"""Сводка состояния: источники, объёмы, дедуп, префильтр, последние прогоны."""

from common import ROOT  # noqa: F401

from zophiel.db import connect


def main() -> None:
    conn = connect()
    try:
        print("== Источники ==")
        for r in conn.execute(
            "SELECT name, type, tier, enabled, last_status, error_count, last_success_at "
            "FROM sources ORDER BY enabled DESC, id"
        ):
            state = "on " if r["enabled"] else "off"
            ok = (r["last_status"] or "—")[:40]
            print(f"  [{state}] tier{r['tier']} {r['name']:<24} {ok:<42} "
                  f"err={r['error_count']} {r['last_success_at'] or ''}")

        print("\n== Items ==")
        row = conn.execute(
            "SELECT COUNT(*) AS total, "
            "SUM(CASE WHEN is_duplicate=0 AND passed_prefilter=1 THEN 1 ELSE 0 END) AS passed "
            "FROM items WHERE is_duplicate = 0"
        ).fetchone()
        print(f"  всего: {row['total'] or 0}, прошло префильтр (канонические): "
              f"{row['passed'] or 0}")

        print("\n== По источникам (канонические, топ-10) ==")
        for r in conn.execute(
            """SELECT s.name AS name, COUNT(i.id) AS n
               FROM items i JOIN sources s ON s.id = i.first_source_id
               WHERE i.is_duplicate = 0
               GROUP BY s.name ORDER BY n DESC LIMIT 10"""
        ):
            print(f"  {r['name']:<24} {r['n']}")

        print("\n== Самые подхваченные (source_count > 1, топ-5) ==")
        for r in conn.execute(
            """SELECT title, source_count, published_at FROM items
               WHERE is_duplicate = 0 AND source_count > 1
               ORDER BY source_count DESC LIMIT 5"""
        ):
            print(f"  [{r['source_count']} ист.] {(r['title'] or '')[:90]}")

        print("\n== Последние прогоны ==")
        for r in conn.execute(
            "SELECT stage, started_at, items_seen, items_new, items_dup, errors "
            "FROM run_metrics ORDER BY id DESC LIMIT 5"
        ):
            print(f"  {r['started_at']} {r['stage']:<15} seen={r['items_seen']} "
                  f"new={r['items_new']} dup={r['items_dup']} err={r['errors']}")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
