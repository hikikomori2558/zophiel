"""Цикл сбора: обходит источники, пишет items через дедуп+префильтр, обновляет состояние."""

from __future__ import annotations

import dataclasses
import json
import time
import uuid
from typing import Dict, List, Optional, Tuple

from .. import config
from ..db import connect, sync_sources
from ..pipeline.prefilter import Prefilter
from ..pipeline.dedup import upsert_item
from ..textutil import sha256_hex, truncate
from . import arxiv, hn, rss, seclists
from .base import FetchedItem, utcnow
from .net import FetchError, build_client


def _adapter(row) -> Tuple:
    """Возвращает (fetch_fn, возвращает_meta) для типа источника."""
    if row["type"] in ("rss", "atom"):
        return rss.fetch_items, True
    if row["type"] == "arxiv":
        return arxiv.fetch_latest, False
    if row["type"] == "hn":
        return hn.fetch_incremental, False
    if row["type"] == "seclists":
        return seclists.fetch_incremental, False
    return None, False


def _due(row) -> bool:
    """Прошёл ли интервал опроса с момента последнего успеха (ТЗ 3.1.3)."""
    if not row["last_success_at"]:
        return True
    from datetime import datetime, timedelta, timezone

    try:
        last_dt = datetime.strptime(row["last_success_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return True
    return datetime.now(timezone.utc) - last_dt >= timedelta(minutes=row["poll_interval_minutes"])


def save_raw(source_name: str, item: FetchedItem) -> str:
    """Сырой дамп item в raw storage (ТЗ 3.1.5). Возвращает относительный путь."""
    raw_root = config.raw_dir()
    cap = int(config.settings().get("text", {}).get("raw_max_chars", 50000))
    payload = dataclasses.asdict(item)
    if payload.get("body"):
        payload["body"] = payload["body"][:cap]
    digest = sha256_hex(payload["guid"] + payload["title"] + (payload.get("body") or ""))[:16]
    month = (item.published_at or utcnow())[:7].replace("-", "")
    path = raw_root / source_name / month / f"{digest}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return str(path.relative_to(config.ROOT))


def run_cycle(
    only: Optional[List[str]] = None,
    types: Optional[List[str]] = None,
    force: bool = False,
) -> Dict[str, dict]:
    cfg = config.settings()
    conn = connect()
    try:
        sync_sources(conn, config.load_sources())
        pf = Prefilter(config.load_keywords())
        body_cap = int(cfg.get("text", {}).get("max_body_chars", 4000))

        run_id = uuid.uuid4().hex[:12]
        started = utcnow()
        summary: Dict[str, dict] = {}
        notes = []

        rows = conn.execute("SELECT * FROM sources WHERE enabled = 1 ORDER BY id").fetchall()
        with build_client(cfg) as client:
            for row in rows:
                name = row["name"]
                if only and name not in only:
                    continue
                if types and row["type"] not in types:
                    continue
                fetch_fn, gives_meta = _adapter(row)
                if fetch_fn is None:
                    continue
                if not force and not _due(row):
                    summary[name] = {"status": "skipped_interval"}
                    continue

                st = {"status": "ok", "seen": 0, "new": 0, "dup": 0, "passed": 0}
                conn.execute(
                    "UPDATE sources SET last_fetch_at = ? WHERE id = ?", (utcnow(), row["id"])
                )
                conn.commit()
                try:
                    result = fetch_fn(row, client, cfg)
                    items, new_state = (result if gives_meta else (result, None))

                    for it in items:
                        st["seen"] += 1
                        it.body = truncate(it.body, body_cap)
                        it.raw_extra["raw_path"] = save_raw(name, it)
                        status = upsert_item(conn, it, row, pf)
                        if status == "new":
                            st["new"] += 1
                            passed = conn.execute(
                                "SELECT passed_prefilter FROM items WHERE guid = ?", (it.guid,)
                            ).fetchone()
                            if passed and passed["passed_prefilter"]:
                                st["passed"] += 1
                        else:
                            st["dup"] += 1
                    conn.commit()

                    if new_state:
                        meta = json.loads(row["meta"] or "{}")
                        meta.update(new_state)
                        conn.execute(
                            "UPDATE sources SET meta = ?, etag = ?, last_modified = ? WHERE id = ?",
                            (
                                json.dumps(meta, ensure_ascii=False),
                                new_state.get("etag", row["etag"]),
                                new_state.get("last_modified", row["last_modified"]),
                                row["id"],
                            ),
                        )
                    conn.execute(
                        "UPDATE sources SET last_success_at = ?, last_status = 'ok', error_count = 0 WHERE id = ?",
                        (utcnow(), row["id"]),
                    )
                    conn.commit()
                except (FetchError, Exception) as e:
                    conn.rollback()
                    note = f"{name}: {type(e).__name__}: {e}"
                    notes.append(note)
                    conn.execute(
                        "UPDATE sources SET last_status = ?, error_count = error_count + 1 WHERE id = ?",
                        (f"error: {str(e)[:200]}", row["id"]),
                    )
                    conn.commit()
                    st["status"] = "error"
                summary[name] = st

        finished = utcnow()
        conn.execute(
            """INSERT INTO run_metrics (run_id, stage, started_at, finished_at, items_seen,
               items_new, items_dup, items_passed_prefilter, errors, notes)
               VALUES (?, 'collect', ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                run_id,
                started,
                finished,
                sum(s.get("seen", 0) for s in summary.values()),
                sum(s.get("new", 0) for s in summary.values()),
                sum(s.get("dup", 0) for s in summary.values()),
                sum(s.get("passed", 0) for s in summary.values()),
                sum(1 for s in summary.values() if s.get("status") == "error"),
                "; ".join(notes),
            ),
        )
        conn.commit()
        return summary
    finally:
        conn.close()
