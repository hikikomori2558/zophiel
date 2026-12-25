#!/usr/bin/env python3
"""Волна 1: NVD full dump → CWE-разметка → таксономия.

1. Скачать NVD full JSON dump (модифицированный = самый свежий, полный = архив)
2. Распаковать, спарсить, извлечь CWE для каждого CVE
3. Маппить CWE → наш класс таксономии
4. Создать таблицу cwe_labels и заполнить
5. Применить к корпусу (эффективная разметка ВСЕХ 190K items)

SSRF-безопасность: только nvd.nist.gov (allowlisted).
"""
import gzip
import json
import os
import sqlite3
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, "/opt/zophiel")

NVD_DIR = Path("/opt/zophiel/data/mitre")
DB = "/opt/zophiel/data/zophiel.db"

# === CWE → наша таксономия (7 классов) ===
CWE_MAP = {
    # identity_auth
    "CWE-287": "identity_auth", "CWE-288": "identity_auth", "CWE-290": "identity_auth",
    "CWE-294": "identity_auth", "CWE-295": "identity_auth", "CWE-303": "identity_auth",
    "CWE-305": "identity_auth", "CWE-306": "identity_auth", "CWE-307": "identity_auth",
    "CWE-308": "identity_auth", "CWE-346": "identity_auth", "CWE-384": "identity_auth",
    "CWE-613": "identity_auth", "CWE-614": "identity_auth", "CWE-620": "identity_auth",
    "CWE-640": "identity_auth", "CWE-645": "identity_auth", "CWE-798": "identity_auth",
    "CWE-352": "identity_auth", "CWE-345": "identity_auth", "CWE-347": "identity_auth",
    "CWE-284": "identity_auth", "CWE-639": "identity_auth", "CWE-522": "identity_auth",
    "CWE-521": "identity_auth", "CWE-291": "identity_auth", "CWE-302": "identity_auth",
    "CWE-285": "identity_auth", "CWE-592": "identity_auth", "CWE-732": "identity_auth",
    # parsing_differential
    "CWE-79": "parsing_differential", "CWE-89": "parsing_differential",
    "CWE-94": "parsing_differential", "CWE-502": "parsing_differential",
    "CWE-77": "parsing_differential", "CWE-78": "parsing_differential",
    "CWE-611": "parsing_differential", "CWE-643": "parsing_differential",
    "CWE-91": "parsing_differential", "CWE-95": "parsing_differential",
    "CWE-917": "parsing_differential", "CWE-74": "parsing_differential",
    "CWE-75": "parsing_differential", "CWE-80": "parsing_differential",
    "CWE-83": "parsing_differential", "CWE-85": "parsing_differential",
    "CWE-87": "parsing_differential", "CWE-88": "parsing_differential",
    "CWE-90": "parsing_differential", "CWE-93": "parsing_differential",
    "CWE-436": "parsing_differential", "CWE-435": "parsing_differential",
    "CWE-439": "parsing_differential", "CWE-116": "parsing_differential",
    "CWE-843": "parsing_differential", "CWE-838": "parsing_differential",
    # protocol_confusion
    "CWE-319": "protocol_confusion", "CWE-326": "protocol_confusion",
    "CWE-327": "protocol_confusion", "CWE-328": "protocol_confusion",
    "CWE-330": "protocol_confusion", "CWE-338": "protocol_confusion",
    "CWE-359": "protocol_confusion", "CWE-325": "protocol_confusion",
    "CWE-321": "protocol_confusion", "CWE-334": "protocol_confusion",
    "CWE-337": "protocol_confusion", "CWE-759": "protocol_confusion",
    "CWE-760": "protocol_confusion", "CWE-916": "protocol_confusion",
    "CWE-1240": "protocol_confusion",
    # supply_chain
    "CWE-494": "supply_chain", "CWE-427": "supply_chain",
    "CWE-1357": "supply_chain", "CWE-1329": "supply_chain",
    "CWE-426": "supply_chain", "CWE-428": "supply_chain",
    "CWE-135": "supply_chain",
    # hardware_firmware
    "CWE-119": "hardware_firmware", "CWE-120": "hardware_firmware",
    "CWE-121": "hardware_firmware", "CWE-122": "hardware_firmware",
    "CWE-125": "hardware_firmware", "CWE-787": "hardware_firmware",
    "CWE-190": "hardware_firmware", "CWE-191": "hardware_firmware",
    "CWE-400": "hardware_firmware", "CWE-401": "hardware_firmware",
    "CWE-415": "hardware_firmware", "CWE-416": "hardware_firmware",
    "CWE-476": "hardware_firmware", "CWE-754": "hardware_firmware",
    # trust_boundary
    "CWE-250": "trust_boundary", "CWE-264": "trust_boundary",
    "CWE-266": "trust_boundary", "CWE-269": "trust_boundary",
    "CWE-22": "trust_boundary", "CWE-23": "trust_boundary",
    "CWE-59": "trust_boundary", "CWE-98": "trust_boundary",
    "CWE-200": "trust_boundary", "CWE-201": "trust_boundary",
    "CWE-212": "trust_boundary", "CWE-425": "trust_boundary",
    "CWE-668": "trust_boundary", "CWE-1021": "trust_boundary",
    "CWE-1188": "trust_boundary", "CWE-1220": "trust_boundary",
}


def download_nvd_dump():
    """Скачивает NVD full dump (все года) — лучше один большой файл."""
    dump_file = NVD_DIR / "nvd_full.json.gz"
    if dump_file.exists() and dump_file.stat().st_size > 1000000:
        print(f"NVD dump уже есть: {dump_file} ({dump_file.stat().st_size // 1024 // 1024} МБ)")
        return dump_file

    url = "https://nvd.nist.gov/feeds/json/cve/1.1/nvdcve-1.1-modified.json.gz"
    print(f"Качаю NVD dump: {url}")
    os.makedirs(NVD_DIR, exist_ok=True)
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
        "Accept": "application/gzip",
    })
    with urllib.request.urlopen(req, timeout=60) as response:
        with open(str(dump_file), "wb") as f:
            f.write(response.read())
    print(f"Скачано: {dump_file.stat().st_size // 1024} КБ")
    return dump_file


def parse_nvd_dump(dump_file):
    """Распаковывает и парсит NVD dump, извлекает CWE для каждого CVE."""
    cve_to_cwe = {}
    with gzip.open(str(dump_file), "rt", encoding="utf-8") as f:
        data = json.load(f)
        for item in data.get("CVE_Items", []):
            cve_id = item.get("cve", {}).get("CVE_data_meta", {}).get("ID", "")
            if not cve_id:
                continue
            cwes = []
            for problem in item.get("cve", {}).get("problemtype", {}).get(
                    "problemtype_data", []):
                for desc in problem.get("description", []):
                    val = desc.get("value", "")
                    if val.startswith("CWE-") and val != "NVD-CWE-noinfo":
                        cwes.append(val)
            if cwes:
                cve_to_cwe[cve_id] = cwes
    print(f"NVD CVEs с CWE: {len(cve_to_cwe)}")
    return cve_to_cwe


def main():
    # 1) Скачиваем NVD dump
    dump_file = download_nvd_dump()

    # 2) Парсим
    cve_to_cwe = parse_nvd_dump(dump_file)

    # 3) Маппим CWE → таксономию
    cve_to_taxonomy = {}
    for cve, cwes in cve_to_cwe.items():
        for cwe in cwes:
            if cwe in CWE_MAP:
                cve_to_taxonomy[cve] = CWE_MAP[cwe]
                break  # первый попавший CWE определяет класс

    print(f"CVE с маппингом на таксономию: {len(cve_to_taxonomy)}")

    # 4) Записываем в БД
    conn = sqlite3.connect(DB, timeout=120)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS cwe_labels ("
        "cve TEXT PRIMARY KEY, cwe_ids TEXT, taxonomy_class TEXT, "
        "nvd_fetched_at TEXT)"
    )
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    inserted = 0
    for cve, taxonomy_class in cve_to_taxonomy.items():
        cwes = cve_to_cwe.get(cve, [])
        conn.execute(
            "INSERT INTO cwe_labels (cve, cwe_ids, taxonomy_class, nvd_fetched_at) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(cve) DO UPDATE SET "
            "cwe_ids = excluded.cwe_ids, taxonomy_class = excluded.taxonomy_class",
            (cve, json.dumps(cwes), taxonomy_class, now))
        inserted += 1
        if inserted % 10000 == 0:
            conn.commit()
            print(f"  записано {inserted}...")
    conn.commit()
    print(f"Итого записано: {inserted}")

    # 5) Статистика
    print("\n=== РАСПРЕДЕЛЕНИЕ ПО ТАКСОНОМИИ ===")
    for r in conn.execute(
            "SELECT taxonomy_class, COUNT(*) n FROM cwe_labels "
            "WHERE taxonomy_class IS NOT NULL GROUP BY taxonomy_class ORDER BY n DESC"):
        print(f"  {r['taxonomy_class']:<25} {r['n']}")

    # 6) Сколько из наших enrichment-CVE размечены
    our_cves = {r[0] for r in conn.execute(
        "SELECT DISTINCT cve FROM enrichment WHERE cve != ''").fetchall()}
    labeled_ours = len(our_cves & set(cve_to_taxonomy.keys()))
    print(f"\nНаши enrichment CVE: {len(our_cves)} | размечено через NVD: {labeled_ours} "
          f"({labeled_ours/max(len(our_cves),1):.0%})")

    # 7) Схлопнутая таксономия (4 класса)
    COLLAPSE = {
        "ai_agent_trust": "ai_agent_trust",
        "trust_boundary": "trust_boundary",
        "parsing_differential": "technical_boundary",
        "protocol_confusion": "technical_boundary",
        "hardware_firmware": "infrastructure",
        "supply_chain": "infrastructure",
        "identity_auth": "infrastructure",
    }
    print("\n=== СХЛОПНУТАЯ ТАКСОНОМИЯ (4 класса) ===")
    for collapsed in ["ai_agent_trust", "trust_boundary", "technical_boundary",
                      "infrastructure"]:
        total = sum(cve_to_taxonomy.get(c, "") == collapsed
                    for c in cve_to_taxonomy)
        print(f"  {collapsed:<25} {total}")

    # 8) Ворота G0-2: сколько enrichment CVE получили таксономию
    print(f"\n=== ВОРОТА G0-2 ===")
    print(f" enrichment CVE размечено: {labeled_ours}/{len(our_cves)} = "
          f"{labeled_ours/max(len(our_cves),1):.0%} (порог 95%)")

    conn.close()


if __name__ == "__main__":
    main()
