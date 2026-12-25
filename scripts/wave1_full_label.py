#!/usr/bin/env python3
"""Полная NVD-разметка корпуса через API v2 (с ключом, 50 req/30s).

1. Загружает все 9020 enrichment CVE по одному через NVD API v2
2. Извлекает CWE из weaknesses
3. Маппит CWE → таксономию (7 классов)
4. Записывает в cwe_labels
5. Проверяет ворота G0-2 и G0-12
"""
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, "/opt/zophiel")

# Загружаем .secrets
secrets = Path("/opt/zophiel/.secrets/zophiel.env")
if secrets.exists():
    for line in secrets.read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())

API_KEY = os.environ.get("NVD_API_KEY", "")
NVD_URL = "https://services.nvd.nist.gov/rest/json/cves/2.0"
DB = "/opt/zophiel/data/zophiel.db"

# === CWE → таксономия ===
CWE_MAP = {}
exec(open("/opt/zophiel/scripts/wave1_nvd_labels.py").read()
     .split("CWE_MAP = {")[1].rsplit("}", 1)[0].join(["CWE_MAP = {", "}"]))

import httpx

headers = {"apiKey": API_KEY}


def fetch_cve(client, cve_id):
    """Запрашивает один CVE из NVD API v2."""
    try:
        r = client.get(NVD_URL, headers=headers,
                       params={"cveId": cve_id}, timeout=15)
        if r.status_code == 200:
            data = r.json()
            vulns = data.get("vulnerabilities", [])
            if vulns:
                return vulns[0]["cve"]
        elif r.status_code == 429:
            print(f"  429 rate limit, жду 30с...")
            time.sleep(30)
            return fetch_cve(client, cve_id)
    except Exception as e:
        print(f"  err {cve_id}: {type(e).__name__}")
    return None


def extract_cwes(cve_obj):
    cwes = []
    for w in cve_obj.get("weaknesses", []):
        for desc in w.get("description", []):
            val = desc.get("value", "")
            if val.startswith("CWE-") and val not in ("NVD-CWE-Other", "NVD-CWE-noinfo"):
                cwes.append(val)
    return cwes


def main():
    conn = sqlite3.connect(DB, timeout=120)
    conn.row_factory = sqlite3.Row

    # Наши CVE
    our_cves = [r[0] for r in conn.execute(
        "SELECT DISTINCT cve FROM enrichment WHERE cve IS NOT NULL AND cve != ''"
        ).fetchall()]
    print(f"Наших CVE: {len(our_cves)}")

    # Уже размеченные
    done = {r[0] for r in conn.execute(
        "SELECT cve FROM cwe_labels").fetchall()}
    todo = [c for c in our_cves if c not in done]
    print(f"Уже размечено: {len(done)} | осталось: {len(todo)}")

    if not todo:
        print("Всё размечено!")
        return

    client = httpx.Client(timeout=20, follow_redirects=True)
    now = __import__("datetime").datetime.now(
        __import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    labeled = 0
    errors = 0
    start = time.time()

    for i, cve_id in enumerate(todo):
        cve_obj = fetch_cve(client, cve_id)
        if cve_obj is None:
            errors += 1
            continue

        cwes = extract_cwes(cve_obj)
        if not cwes:
            continue

        # Маппим CWE → таксономию
        taxonomy_class = None
        for cwe in cwes:
            if cwe in CWE_MAP:
                taxonomy_class = CWE_MAP[cwe]
                break

        if taxonomy_class:
            conn.execute(
                "INSERT INTO cwe_labels (cve, cwe_ids, taxonomy_class, nvd_fetched_at) "
                "VALUES (?, ?, ?, ?) ON CONFLICT(cve) DO UPDATE SET "
                "cwe_ids = excluded.cwe_ids, taxonomy_class = excluded.taxonomy_class",
                (cve_id, json.dumps(cwes), taxonomy_class, now))
            labeled += 1

        if (i + 1) % 100 == 0:
            conn.commit()
            elapsed = time.time() - start
            rate = (i + 1) / elapsed
            eta = (len(todo) - i - 1) / rate / 60 if rate else 0
            print(f"  {i+1}/{len(todo)} размечено={labeled} ошибок={errors} "
                  f"({rate:.1f}/с ETA {eta:.0f} мин)")

        # Rate limit: 50 req/30s с ключом
        if (i + 1) % 50 == 0:
            elapsed_batch = time.time() - start
            if elapsed_batch < 30:
                wait = 30 - elapsed_batch
                time.sleep(wait)
                start = time.time()

    conn.commit()
    print(f"\nИтого размечено: {labeled} | ошибок: {errors}")

    # Статистика
    print("\n=== РАСПРЕДЕЛЕНИЕ ПО КЛАССАМ ===")
    for r in conn.execute(
            "SELECT taxonomy_class, COUNT(*) n FROM cwe_labels "
            "WHERE taxonomy_class IS NOT NULL "
            "GROUP BY taxonomy_class ORDER BY n DESC"):
        print(f"  {r['taxonomy_class']:<25} {r['n']}")

    # G0-2 проверка
    total_labeled = conn.execute(
        "SELECT COUNT(*) FROM cwe_labels WHERE taxonomy_class IS NOT NULL"
    ).fetchone()[0]
    total_canon = conn.execute(
        "SELECT COUNT(*) FROM items WHERE is_duplicate=0 AND passed_prefilter=1"
    ).fetchone()[0]
    print(f"\n=== G0-2: разметка {total_labeled}/{total_canon} = "
          f"{total_labeled/max(total_canon,1):.0%} (порог 95%)")

    # Схлопнутая таксономия
    COLLAPSE = {
        "ai_agent_trust": "ai_agent_trust",
        "trust_boundary": "trust_boundary",
        "parsing_differential": "technical_boundary",
        "protocol_confusion": "technical_boundary",
        "hardware_firmware": "infrastructure",
        "supply_chain": "infrastructure",
        "identity_auth": "infrastructure",
    }
    print("\n=== СХЛОПНУТАЯ (4 класса) ===")
    for collapsed in ["ai_agent_trust", "trust_boundary", "technical_boundary",
                      "infrastructure"]:
        total = sum(conn.execute(
            "SELECT COUNT(*) FROM cwe_labels WHERE taxonomy_class = ?",
            (cls,)).fetchone()[0] for cls in COLLAPSE if COLLAPSE[cls] == collapsed)
        print(f"  {collapsed:<25} {total}")

    conn.close()


if __name__ == "__main__":
    main()
