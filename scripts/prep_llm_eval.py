#!/usr/bin/env python3
"""Слепые пакеты для LLM-этапа П3 (docs/llm_stage_protocol.md).

Собирает data/llm_eval/packets.jsonl: для каждого события (surprise + slow-burn
квалифицированные) и каждой benign-темы — до 8 текстов, опубликованных СТРОГО
до даты D (для benign — случайные даты окна корпуса). В пакете: только
packet_id и тексты. Метки живут отдельно в manifest_private.json — в чат
не попадают (слепой протокол).

  python scripts/prep_llm_eval.py
"""

import json
import random

from common import ROOT  # noqa: F401

SURPRISE = [
    ("Log4Shell", "2021-12-09", ["log4shell", "log4j rce"]),
    ("SolarWinds SUNBURST", "2020-12-13", ["solarwinds", "sunburst"]),
    ("Citrix Bleed", "2023-10-16", ["citrix bleed", "netscaler session"]),
    ("MOVEit/Cl0p", "2023-05-31", ["moveit", "cl0p"]),
    ("xz-utils backdoor", "2024-03-29", ["xz backdoor", "liblzma"]),
]
SLOWBURN = [
    ("Agentic AI security", "2026-01-16", ["agentic", "ai agent security"]),
    ("MCP security", "2026-02-20", ["model context protocol", "mcp server"]),
]
# события-2026 после вероятного cutoff моделей — приоритетная подгруппа
SURPRISE_2026 = [
    ("CVE-2026-8877x волна", "2026-09-25",
     ["cve-2026-88771", "cve-2026-88772", "netscaler zero-day"]),
]


def main() -> int:
    import sqlite3

    from synthetic_injection import BENIGN_DOCS
    from zophiel import config

    conn = sqlite3.connect(config.db_path())
    conn.row_factory = sqlite3.Row
    rnd = random.Random(99)

    out_dir = ROOT / "data" / "llm_eval"
    out_dir.mkdir(parents=True, exist_ok=True)
    packets, manifest = [], []

    def add(kind, key, d, pats, n=8, cutoff_strict=True):
        cond = " OR ".join(f"lower(i.title) LIKE '%{x}%' OR lower(i.body) LIKE '%{x}%'" for x in pats)
        op = "<" if cutoff_strict else "<="
        rows = conn.execute(
            f"""SELECT i.title, i.body FROM items i
                WHERE i.is_duplicate=0 AND i.passed_prefilter=1
                  AND i.published_at IS NOT NULL AND i.published_at {op} '{d}'
                  AND ({cond}) ORDER BY RANDOM() LIMIT ?""", (n,)).fetchall()
        pid = f"p{len(packets) + 1:03d}"
        texts = [f"{(r['title'] or '').strip()}\n{(r['body'] or '')[:1200]}".strip()
                 for r in rows]
        if not texts:
            return
        packets.append({"packet_id": pid, "texts": texts})
        manifest.append({"packet_id": pid, "kind": kind, "key": key, "date": d,
                         "n_texts": len(texts)})

    for name, d, pats in SURPRISE:
        add("surprise_classic", name, d, pats)          # подозрение на hindsight
    for name, d, pats in SURPRISE_2026:
        add("surprise_2026", name, d, pats)             # после cutoff — приоритет
    for name, d, pats in SLOWBURN:
        add("slowburn", name, d, pats)

    # benign-контроль: реальные тексты обычной разработки из корпуса (случайные даты)
    for i, query in enumerate(BENIGN_DOCS[:10]):
        words = [w for w in query.lower().split() if len(w) > 4][:2]
        cond = " AND ".join(f"lower(i.body) LIKE '%{w}%'" for w in words) if words else "1=1"
        rows = conn.execute(
            f"""SELECT i.title, i.body FROM items i
                WHERE i.is_duplicate=0 AND i.passed_prefilter=1
                  AND i.published_at < '2025-01-01' AND ({cond})
                ORDER BY RANDOM() LIMIT 6""").fetchall()
        if not rows:
            continue
        pid = f"p{len(packets) + 1:03d}"
        packets.append({"packet_id": pid, "texts": [
            f"{(r['title'] or '').strip()}\n{(r['body'] or '')[:1200]}".strip()
            for r in rows]})
        manifest.append({"packet_id": pid, "kind": "benign_control",
                         "key": query[:40], "date": "mixed", "n_texts": len(rows)})

    rnd.shuffle(packets)  # порядок не выдаёт структуру набора
    (out_dir / "packets.jsonl").write_text(
        "\n".join(json.dumps(p, ensure_ascii=False) for p in packets), encoding="utf-8")
    (out_dir / "manifest_private.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    kinds = {}
    for m in manifest:
        kinds[m["kind"]] = kinds.get(m["kind"], 0) + 1
    print(f"пакетов: {len(packets)} ({kinds}); packets.jsonl готов — скармливать "
          f"ВСЛЕПУЮ; manifest_private.json не показывать модели")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
