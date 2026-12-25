#!/usr/bin/env python3
"""Полная NVD-разметка через API (ключ даёт 50 req/30s)."""
import json, sqlite3, time, os, sys
sys.path.insert(0, "/opt/zophiel")

# Загружаем ключ
for line in open("/opt/zophiel/.secrets/zophiel.env"):
    if "=" in line and not line.startswith("#"):
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())
API_KEY = os.environ.get("NVD_API_KEY", "")

# Загружаем CWE_MAP
CWE_MAP = json.load(open("/opt/zophiel/data/mitre/cwe_map.json"))

conn = sqlite3.connect("/opt/zophiel/data/zophiel.db", timeout=120)

# Наши CVE
our = set()
for r in conn.execute("SELECT DISTINCT cve FROM enrichment WHERE cve IS NOT NULL AND cve != 0 AND cve != ''"):
    our.add(str(r[0]))

# Уже размеченные
done = set()
for r in conn.execute("SELECT cve FROM cwe_labels"):
    done.add(r[0])

todo = sorted(our - done)
print(f"Наши: {len(our)} | размечено: {len(done)} | осталось: {len(todo)}", flush=True)

if not todo:
    print("Всё размечено!")
    sys.exit(0)

import httpx
client = httpx.Client(timeout=20)
headers = {"apiKey": API_KEY}
labeled = 0
errors = 0
start = time.time()

for i, cve_id in enumerate(todo):
    try:
        r = client.get("https://services.nvd.nist.gov/rest/json/cves/2.0",
                       headers=headers, params={"cveId": cve_id}, timeout=15)
        if r.status_code == 429:
            print("  429 rate limit, жду 30с...", flush=True)
            time.sleep(30)
            r = client.get("https://services.nvd.nist.gov/rest/json/cves/2.0",
                          headers=headers, params={"cveId": cve_id}, timeout=15)
        if r.status_code != 200:
            errors += 1
            continue
        vulns = r.json().get("vulnerabilities", [])
        if not vulns:
            continue
        cve_obj = vulns[0]["cve"]
        cwes = []
        for w in cve_obj.get("weaknesses", []):
            for desc in w.get("description", []):
                val = desc.get("value", "")
                if val.startswith("CWE-") and val not in ("NVD-CWE-Other", "NVD-CWE-noinfo"):
                    cwes.append(val)
        if not cwes:
            continue
        for cwe in cwes:
            if cwe in CWE_MAP:
                now = __import__("datetime").datetime.now(
                    __import__("datetime").timezone.utc
                ).strftime("%Y-%m-%dT%H:%M:%SZ")
                conn.execute(
                    "INSERT OR REPLACE INTO cwe_labels VALUES (?, ?, ?, ?)",
                    (cve_id, json.dumps(cwes), CWE_MAP[cwe], now))
                labeled += 1
                break
    except Exception as e:
        errors += 1

    if (i + 1) % 50 == 0:
        conn.commit()
        elapsed = time.time() - start
        rate = (i + 1) / elapsed if elapsed else 0
        eta = (len(todo) - i - 1) / rate / 60 if rate else 0
        print(f"  {i+1}/{len(todo)} labeled={labeled} err={errors} ({rate:.1f}/s ETA {eta:.0f}m)", flush=True)
        batch_time = time.time() - start
        if batch_time < 30:
            time.sleep(30 - batch_time)
            start = time.time()

conn.commit()
total = conn.execute("SELECT COUNT(*) FROM cwe_labels").fetchone()[0]
print(f"\nИТОГО: labeled={labeled} errors={errors} total_cwe_labels={total}", flush=True)

# Распределение
print("\n=== ФИНАЛЬНОЕ РАСПРЕДЕЛЕНИЕ ===", flush=True)
for r in conn.execute("SELECT taxonomy_class, COUNT(*) n FROM cwe_labels WHERE taxonomy_class IS NOT NULL GROUP BY taxonomy_class ORDER BY n DESC"):
    print(f"  {r[0]:<25} {r[1]}", flush=True)

final_labeled = len(our & set(r[0] for r in conn.execute("SELECT cve FROM cwe_labels")))
pct = round(final_labeled / max(len(our), 1) * 100)
print(f"\nПокрытие enrichment: {final_labeled}/{len(our)} = {pct}%", flush=True)
conn.close()
