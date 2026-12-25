import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from zophiel.collector.base import FetchedItem
from zophiel.db import SCHEMA
from zophiel.pipeline.dedup import upsert_item
from zophiel.pipeline.prefilter import Prefilter


def make_db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    conn.execute(
        "INSERT INTO sources (name, type, tier) VALUES ('test-a', 'rss', 1)"
    )
    conn.execute(
        "INSERT INTO sources (name, type, tier) VALUES ('test-b', 'rss', 1)"
    )
    conn.commit()
    return conn


def item(guid, title, body="some body text"):
    return FetchedItem(guid=guid, url_norm=guid, title=title, body=body, published_at="2026-01-01T00:00:00Z")


def test_first_insert_is_new_and_sets_cluster():
    conn = make_db()
    src = conn.execute("SELECT * FROM sources WHERE name='test-a'").fetchone()
    pf = Prefilter({"include": [], "exclude": []})
    assert upsert_item(conn, item("u1", "Title one"), src, pf) == "new"
    row = conn.execute("SELECT * FROM items").fetchone()
    assert row["cluster_id"] == row["id"]
    assert row["is_duplicate"] == 0


def test_same_guid_different_source_merges():
    conn = make_db()
    pf = Prefilter({"include": [], "exclude": []})
    src_a = conn.execute("SELECT * FROM sources WHERE name='test-a'").fetchone()
    src_b = conn.execute("SELECT * FROM sources WHERE name='test-b'").fetchone()
    upsert_item(conn, item("u1", "Title one", "body one"), src_a, pf)
    assert upsert_item(conn, item("u1", "Title one", "body one"), src_b, pf) == "dup_guid"
    row = conn.execute("SELECT source_count FROM items WHERE guid='u1'").fetchone()
    assert row["source_count"] == 2


def test_same_title_hash_marks_duplicate():
    conn = make_db()
    pf = Prefilter({"include": [], "exclude": []})
    src = conn.execute("SELECT * FROM sources WHERE name='test-a'").fetchone()
    upsert_item(conn, item("u1", "Same headline here", "identical text"), src, pf)
    status = upsert_item(conn, item("u2", "SAME headline HERE!!", "identical text"), src, pf)
    assert status == "dup_hash"
    canon = conn.execute("SELECT id FROM items WHERE guid='u1'").fetchone()["id"]
    dup = conn.execute("SELECT cluster_id, is_duplicate FROM items WHERE guid='u2'").fetchone()
    assert dup["cluster_id"] == canon
    assert dup["is_duplicate"] == 1
