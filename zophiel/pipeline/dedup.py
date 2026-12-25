"""Дедупликация уровней 1-2 (ТЗ 3.2): URL и хэш заголовка+текста; уровень 3 (эмбеддинги) — этап 2."""

from __future__ import annotations

import sqlite3
from typing import Optional

from ..collector.base import FetchedItem, utcnow
from ..textutil import title_key
from .prefilter import Prefilter


def _merge_source(conn: sqlite3.Connection, canonical_id: int, source_id: int) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO item_sources (item_id, source_id, first_seen_at) VALUES (?, ?, ?)",
        (canonical_id, source_id, utcnow()),
    )
    conn.execute(
        """UPDATE items SET source_count =
             (SELECT COUNT(*) FROM item_sources WHERE item_id = ?)
           WHERE id = ?""",
        (canonical_id, canonical_id),
    )


def _canonical_id(conn: sqlite3.Connection, item_id: int) -> int:
    row = conn.execute("SELECT cluster_id FROM items WHERE id = ?", (item_id,)).fetchone()
    return int(row["cluster_id"] or item_id)


def upsert_item(conn: sqlite3.Connection, item: FetchedItem, source_row, pf: Prefilter) -> str:
    """Вставка item с дедупликацией. Возвращает 'new' | 'dup_guid' | 'dup_hash'."""
    sid = source_row["id"]
    tier = source_row["tier"]
    now = utcnow()
    raw_path = item.raw_extra.get("raw_path")

    existing = conn.execute("SELECT id FROM items WHERE guid = ?", (item.guid,)).fetchone()
    if existing:
        canon = _canonical_id(conn, existing["id"])
        _merge_source(conn, canon, sid)
        return "dup_guid"

    th = title_key(item.title, item.body)
    canon_row = conn.execute(
        "SELECT id FROM items WHERE title_hash = ? AND is_duplicate = 0 ORDER BY id LIMIT 1",
        (th,),
    ).fetchone()

    if canon_row:
        conn.execute(
            """INSERT INTO items (guid, url_norm, title, body, published_at, fetched_at,
                 first_source_id, title_hash, cluster_id, is_duplicate, raw_path)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)""",
            (item.guid, item.url_norm, item.title, item.body, item.published_at, now,
             sid, th, canon_row["id"], raw_path),
        )
        _merge_source(conn, canon_row["id"], sid)
        return "dup_hash"

    passed, reason = pf.decide(item.title, item.body, tier)
    cur = conn.execute(
        """INSERT INTO items (guid, url_norm, title, body, published_at, fetched_at,
             first_source_id, title_hash, is_duplicate, passed_prefilter, prefilter_reason, raw_path)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)""",
        (item.guid, item.url_norm, item.title, item.body, item.published_at, now,
         sid, th, 1 if passed else 0, reason, raw_path),
    )
    item_id = cur.lastrowid
    conn.execute("UPDATE items SET cluster_id = ? WHERE id = ?", (item_id, item_id))
    _merge_source(conn, item_id, sid)
    return "new"
