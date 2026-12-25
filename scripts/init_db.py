#!/usr/bin/env python3
"""Создание схемы БД + синхронизация реестра источников (ТЗ 4.3.1, этап 0)."""

from common import ROOT  # noqa: F401

from zophiel import config
from zophiel.db import connect, init_db, sync_sources


def main() -> None:
    init_db()
    conn = connect()
    try:
        names = sync_sources(conn, config.load_sources())
        n_tables = len(conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall())
        print(f"OK: {n_tables} таблиц, источников в реестре: {len(names)}")
        for r in conn.execute("SELECT name, type, tier, enabled FROM sources ORDER BY id"):
            print(f"  {'on ' if r['enabled'] else 'off'} tier{r['tier']} {r['type']:<8} {r['name']}")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
