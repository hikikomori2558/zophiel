"""SQLite: схема всех таблиц ТЗ 4.3.1, подключения, синхронизация реестра источников."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import config

SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS sources (
  id INTEGER PRIMARY KEY,
  name TEXT UNIQUE NOT NULL,
  type TEXT NOT NULL,                      -- rss | arxiv | hn | seclists | kev | epss | threatfox | greynoise
  url TEXT,
  tier INTEGER NOT NULL DEFAULT 2,
  poll_interval_minutes INTEGER NOT NULL DEFAULT 60,
  enabled INTEGER NOT NULL DEFAULT 1,
  etag TEXT,
  last_modified TEXT,
  last_fetch_at TEXT,
  last_success_at TEXT,
  last_status TEXT,
  error_count INTEGER NOT NULL DEFAULT 0,
  meta TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS items (
  id INTEGER PRIMARY KEY,
  guid TEXT UNIQUE NOT NULL,               -- нормализованный URL или source-специфичный id
  url_norm TEXT,
  title TEXT NOT NULL,
  body TEXT,
  published_at TEXT,
  fetched_at TEXT NOT NULL,
  first_source_id INTEGER REFERENCES sources(id),
  title_hash TEXT NOT NULL,                -- sha256(норм. заголовок + 200 симв. текста), уровень 2 дедупа
  cluster_id INTEGER,                      -- канонический item данной группы дубликатов
  is_duplicate INTEGER NOT NULL DEFAULT 0,
  source_count INTEGER NOT NULL DEFAULT 1, -- число независимых источников (сигнал 3.2.2)
  vector BLOB,                             -- float16, этап 2
  novelty REAL,
  novelty_in_class REAL,
  novelty_lex REAL,                        -- лексическая новизна (N1): OOV-доля против словаря 90д
  passed_prefilter INTEGER,
  prefilter_reason TEXT,
  raw_path TEXT
);
CREATE INDEX IF NOT EXISTS idx_items_title_hash ON items(title_hash);
CREATE INDEX IF NOT EXISTS idx_items_cluster ON items(cluster_id);
CREATE INDEX IF NOT EXISTS idx_items_published ON items(published_at);
CREATE INDEX IF NOT EXISTS idx_items_prefilter ON items(passed_prefilter);
CREATE INDEX IF NOT EXISTS idx_items_source_fetched ON items(first_source_id, fetched_at);
CREATE INDEX IF NOT EXISTS idx_items_dup ON items(is_duplicate);
CREATE INDEX IF NOT EXISTS idx_items_fetched ON items(fetched_at);
CREATE INDEX IF NOT EXISTS idx_items_novelty_lex ON items(novelty_lex);

CREATE TABLE IF NOT EXISTS item_sources (
  item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
  source_id INTEGER NOT NULL REFERENCES sources(id),
  first_seen_at TEXT NOT NULL,
  PRIMARY KEY (item_id, source_id)
);

CREATE TABLE IF NOT EXISTS llm_analysis (        -- этап 3, ТЗ 3.6
  id INTEGER PRIMARY KEY,
  item_id INTEGER NOT NULL UNIQUE REFERENCES items(id) ON DELETE CASCADE,
  prompt_version TEXT NOT NULL,
  raw_response TEXT NOT NULL,
  parsed TEXT,                                   -- полный JSON схемы 3.6.3
  attack_class TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS enrichment (          -- этап 4, ТЗ 3.8
  id INTEGER PRIMARY KEY,
  item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
  cve TEXT NOT NULL,
  epss REAL,
  kev INTEGER,
  threatfox_ioc INTEGER,
  checked_at TEXT NOT NULL,
  UNIQUE (item_id, cve)
);
CREATE INDEX IF NOT EXISTS idx_enr_item ON enrichment(item_id);

CREATE TABLE IF NOT EXISTS cve_facts (           -- точка правды по CVE (ветка B)
  cve TEXT PRIMARY KEY,
  kev_date TEXT,
  kev_desc TEXT,
  epss REAL,
  epss_prev REAL,
  epss_delta REAL,
  threatfox INTEGER,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS telemetry_series (    -- ветка B, ТЗ 3.9/3.10
  id INTEGER PRIMARY KEY,
  series TEXT NOT NULL,                          -- kev.added | epss.<cve> | gn.<tag> | tf.<malware> | hp.*
  ts TEXT NOT NULL,                              -- сутки YYYY-MM-DD
  value REAL NOT NULL,
  meta TEXT,
  UNIQUE (series, ts)
);
CREATE INDEX IF NOT EXISTS idx_ts_series ON telemetry_series(series, ts);

CREATE TABLE IF NOT EXISTS sensor_days (         -- этап 7, ТЗ 3.10
  day TEXT PRIMARY KEY,
  payload TEXT NOT NULL,                         -- JSON: hits по портам, uniq_srcs, sessions
  smoke_test INTEGER NOT NULL DEFAULT 0,
  ingested_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS trend_snapshots (     -- ТЗ 3.7
  week TEXT NOT NULL,
  attack_class TEXT NOT NULL,
  items_count INTEGER,
  weighted_count REAL,
  novelty_avg REAL,
  scale_avg REAL,
  maturity_share REAL,
  momentum REAL,
  meta TEXT,
  PRIMARY KEY (week, attack_class)
);

CREATE TABLE IF NOT EXISTS alerts (              -- ТЗ 3.7.4/3.12.4
  id INTEGER PRIMARY KEY,
  created_at TEXT NOT NULL,
  source_type TEXT NOT NULL,                     -- text | known_pattern | sensor | system
  subject TEXT NOT NULL,
  severity TEXT,
  title TEXT NOT NULL,
  body TEXT NOT NULL,                            -- обязательное человеко-читаемое обоснование
  status TEXT NOT NULL DEFAULT 'new',
  meta TEXT
);

CREATE TABLE IF NOT EXISTS feedback (            -- ТЗ 3.11
  id INTEGER PRIMARY KEY,
  item_id INTEGER REFERENCES items(id) ON DELETE CASCADE,
  alert_id INTEGER REFERENCES alerts(id) ON DELETE CASCADE,
  label TEXT NOT NULL,                           -- relevant | noise | false_novelty
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS run_metrics (         -- ТЗ 6.4
  id INTEGER PRIMARY KEY,
  run_id TEXT NOT NULL,
  stage TEXT NOT NULL,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  items_seen INTEGER NOT NULL DEFAULT 0,
  items_new INTEGER NOT NULL DEFAULT 0,
  items_dup INTEGER NOT NULL DEFAULT 0,
  items_passed_prefilter INTEGER NOT NULL DEFAULT 0,
  errors INTEGER NOT NULL DEFAULT 0,
  notes TEXT
);

CREATE TABLE IF NOT EXISTS graph_runs (          -- графовый подход, ТЗ 10.1b (kNN + Leiden)
  run_id TEXT PRIMARY KEY,
  built_at TEXT NOT NULL,
  method TEXT NOT NULL,                          -- leiden
  params TEXT NOT NULL,                          -- JSON: k, min_sim, resolution, period
  n_items INTEGER,
  n_clusters INTEGER,
  modularity REAL,
  notes TEXT
);

CREATE TABLE IF NOT EXISTS graph_clusters (
  run_id TEXT NOT NULL REFERENCES graph_runs(run_id) ON DELETE CASCADE,
  item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
  cluster INTEGER NOT NULL,
  PRIMARY KEY (run_id, item_id)
);
CREATE INDEX IF NOT EXISTS idx_gc_run_cluster ON graph_clusters(run_id, cluster);
"""


def connect(db_path: Optional[Path] = None) -> sqlite3.Connection:
    path = Path(db_path) if db_path else config.db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=60000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(db_path: Optional[Path] = None) -> None:
    conn = connect(db_path)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def sync_sources(conn: sqlite3.Connection, sources_cfg: Dict[str, Any]) -> List[str]:
    """Сверяет таблицу sources с config/sources.yaml (ТЗ 6.5): добавляет новые,
    обновляет параметры, состояние опроса сохраняется. Возвращает имена источников."""
    names = []
    for s in sources_cfg.get("sources", []):
        meta = dict(s.get("meta", {}))
        if s.get("mirror"):  # фолбэк-зеркало для фидов за бот-стенами (rss.py)
            meta["mirror"] = s["mirror"]
        conn.execute(
            """
            INSERT INTO sources (name, type, url, tier, poll_interval_minutes, enabled, meta)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
              type = excluded.type,
              url = excluded.url,
              tier = excluded.tier,
              poll_interval_minutes = excluded.poll_interval_minutes,
              enabled = excluded.enabled,
              meta = excluded.meta
            """,
            (
                s["name"],
                s["type"],
                s.get("url"),
                int(s.get("tier", 2)),
                int(s.get("poll_interval_minutes", 60)),
                1 if s.get("enabled", True) else 0,
                json.dumps(meta, ensure_ascii=False),
            ),
        )
        names.append(s["name"])
    conn.commit()
    return names


def source_row(conn: sqlite3.Connection, name: str) -> Optional[sqlite3.Row]:
    return conn.execute("SELECT * FROM sources WHERE name = ?", (name,)).fetchone()
