#!/usr/bin/env python3
"""Полная переразметка корпуса через расширенный CWE_MAP (807 типов)."""
import json
import sqlite3
from collections import Counter
from datetime import datetime, timezone

DB = "/opt/zophiel/data/zophiel.db"
cwe_map = json.load(open("/opt/zophiel/data/mitre/cwe_map.json"))

conn = sqlite3.connect(DB, timeout=300)
conn.row_factory = sqlite3.Row

# 1) CVE → таксономия из NVD full dump
cve_to_tax = {}
cve_to_cwes = {}
for line in open("/opt/zophiel/data/mitre/nvd_full_dump.jsonl"):
    e = json.loads(line)
    for cwe in e["cwes"]:
        if cwe in cwe_map:
            cve_to_tax[e["id"]] = cwe_map[cwe]
            cve_to_cwes[e["id"]] = e["cwes"]
            break

print(f"CVE с таксономией: {len(cve_to_tax)} из 401K")

# 2) Записываем cwe_labels
conn.execute("DELETE FROM cwe_labels")
now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
for cve, tax in cve_to_tax.items():
    cwe_ids = json.dumps(cve_to_cwes.get(cve, []))
    conn.execute(
        "INSERT OR REPLACE INTO cwe_labels (cve, cwe_ids, taxonomy_class, nvd_fetched_at) "
        "VALUES (?, ?, ?, ?)", (cve, cwe_ids, tax, now))
conn.commit()
print(f"cwe_labels записано: {len(cve_to_tax)}")

# 3) Items с меткой
items = conn.execute("""
    SELECT DISTINCT i.id, c.taxonomy_class
    FROM items i
    JOIN enrichment e ON e.item_id = i.id
    JOIN cwe_labels c ON c.cve = e.cve
    WHERE i.vector IS NOT NULL AND c.taxonomy_class IS NOT NULL
""").fetchall()
print(f"Items с CWE-меткой: {len(items)}")

# 4) Схлопнутая таксономия
COLLAPSE = {
    "ai_agent_trust": "ai_agent_trust",
    "trust_boundary": "trust_boundary",
    "parsing_differential": "technical_boundary",
    "protocol_confusion": "technical_boundary",
    "hardware_firmware": "infrastructure",
    "supply_chain": "infrastructure",
    "identity_auth": "infrastructure",
}
dist = Counter(COLLAPSE.get(r["taxonomy_class"], r["taxonomy_class"]) for r in items)
print("\n=== СХЛОПНУТАЯ (4 класса) ===")
for cls, n in dist.most_common():
    print(f"  {cls:<25} {n}")

# 5) Сравнение с weak
weak = {"ai_agent_trust": 8046, "trust_boundary": 14045, "hardware_firmware": 2136,
        "identity_auth": 1230, "supply_chain": 548, "protocol_confusion": 146,
        "parsing_differential": 81}
print("\n=== WEAK vs CWE-EXPANDED ===")
for cls in weak:
    collapsed = COLLAPSE.get(cls, cls)
    w = weak[cls]
    c = dist.get(collapsed, 0)
    print(f"  {cls:<25} weak={w:>6} → {collapsed:<25} cwe={c:>6}")

conn.close()
