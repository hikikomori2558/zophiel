"""Kill-chain жизненного цикла уязвимости: 5 стадий x 2 трека.

Атакующие: 1 PREDICTED (предиктивная метка, усиленное наблюдение) -> 2 DISCLOSED
(опубликовано) -> 3 POC_DEV (кто-то пишет код) -> 4 PUBLIC (PoC в открытом
доступе) -> 5 EXPLOITED (KEV/ThreatFox/EPSS-скачок).
Защитники: unknown -> aware (вендор узнал) -> patched (фикс выпущен) -> widespread.
Переходы идемпотентны: стадия только растёт, события не дублируются.
"""
import sqlite3
from datetime import datetime, timezone

STAGES = {1: "PREDICTED", 2: "DISCLOSED", 3: "POC_DEV", 4: "PUBLIC", 5: "EXPLOITED"}
DEFENDER = {"unknown": 0, "aware": 1, "patched": 2, "widespread": 3}


def utcnow():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ensure_tables(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS vuln_lifecycle (cve TEXT PRIMARY KEY, stage INTEGER NOT NULL DEFAULT 1, defender_state TEXT NOT NULL DEFAULT 'unknown', product TEXT DEFAULT '', first_seen TEXT, updated_at TEXT, stage_ts TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS lifecycle_events (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, cve TEXT NOT NULL, kind TEXT NOT NULL, value TEXT NOT NULL, detail TEXT DEFAULT '')")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_lc_events_cve ON lifecycle_events(cve)")
    conn.commit()


def _event(conn, cve, kind, value, detail=""):
    conn.execute("INSERT INTO lifecycle_events (ts, cve, kind, value, detail) VALUES (?, ?, ?, ?, ?)", (utcnow(), cve, kind, value, (detail or "")[:500]))


def upsert(conn, cve, stage=None, product="", defender=None, detail=""):
    """Идемпотентное обновление. Возвращает произошедшие переходы."""
    ensure_tables(conn)
    now = utcnow()
    row = conn.execute("SELECT stage, defender_state, product FROM vuln_lifecycle WHERE cve = ?", (cve,)).fetchone()
    transitions = {}
    if row is None:
        st = max(stage or 1, 1)
        dfn = defender or "unknown"
        conn.execute("INSERT INTO vuln_lifecycle (cve, stage, defender_state, product, first_seen, updated_at, stage_ts) VALUES (?, ?, ?, ?, ?, ?, ?)", (cve, st, dfn, (product or "")[:120], now, now, now))
        _event(conn, cve, "stage", str(st), "создан жизненный цикл: " + detail)
        transitions["created_stage"] = st
        conn.commit()
        return transitions
    cur_stage, cur_def, cur_prod = row["stage"], row["defender_state"], row["product"]
    if stage is not None and stage > cur_stage:
        conn.execute("UPDATE vuln_lifecycle SET stage = ?, stage_ts = ?, updated_at = ? WHERE cve = ?", (stage, now, now, cve))
        _event(conn, cve, "stage", str(stage), STAGES.get(cur_stage, cur_stage) + " -> " + STAGES.get(stage, stage) + "; " + detail)
        transitions["stage%d->%d" % (cur_stage, stage)] = STAGES.get(stage, stage)
        cur_stage = stage
    if defender is not None and DEFENDER.get(defender, 0) > DEFENDER.get(cur_def, 0):
        conn.execute("UPDATE vuln_lifecycle SET defender_state = ?, updated_at = ? WHERE cve = ?", (defender, now, cve))
        _event(conn, cve, "defender", defender, cur_def + " -> " + defender + "; " + detail)
        transitions["defender:" + cur_def + "->" + defender] = defender
        cur_def = defender
    if product and product != cur_prod:
        conn.execute("UPDATE vuln_lifecycle SET product = ?, updated_at = ? WHERE cve = ?", ((product or "")[:120], now, cve))
    if transitions:
        conn.commit()
    else:
        conn.rollback()
    return transitions


def mark_widespread_if_old(conn, days=14):
    """Патч >N дней назад + hot-контекст (KEV/EPSS>=0.5) -> widespread."""
    rows = conn.execute("SELECT cve, stage_ts FROM vuln_lifecycle WHERE defender_state = 'patched'").fetchall()
    bumped = []
    for r in rows:
        ts = r["stage_ts"] or ""
        try:
            dt = datetime.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
        except Exception:
            continue
        age = (datetime.now(timezone.utc) - dt).days
        if age < days:
            continue
        hot = conn.execute("SELECT 1 FROM cve_facts WHERE cve = ? AND (kev_date IS NOT NULL OR epss >= ?)", (r["cve"], 0.5)).fetchone()
        if hot:
            t = upsert(conn, r["cve"], defender="widespread", detail="патч %d дн + hot-контекст" % age)
            if t:
                bumped.append(r["cve"])
    return bumped


def all_rows(conn):
    ensure_tables(conn)
    return conn.execute("SELECT cve, stage, defender_state, product, stage_ts FROM vuln_lifecycle ORDER BY stage DESC, updated_at DESC").fetchall()


def events_for(conn, cve, limit=30):
    return conn.execute("SELECT ts, kind, value, detail FROM lifecycle_events WHERE cve = ? ORDER BY id DESC LIMIT ?", (cve, limit)).fetchall()
