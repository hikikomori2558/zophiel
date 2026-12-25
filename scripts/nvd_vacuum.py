#!/usr/bin/env python3
"""Пылесос NVD: качает ВСЕ 401K CVE через API v2, извлекает CWE/CVSS/references.
Один прогон — полный датасет для обучения MLP."""
import json
import os
import sys
import time

sys.path.insert(0, "/opt/zophiel")

# Загружаем ключ
for line in open("/opt/zophiel/.secrets/zophiel.env"):
    if "=" in line and not line.startswith("#"):
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())

API_KEY = os.environ.get("NVD_API_KEY", "")
OUT = "/opt/zophiel/data/mitre/nvd_full_dump.jsonl"

import httpx

headers = {"apiKey": API_KEY}
client = httpx.Client(timeout=30, headers=headers)

def main():
    # Проверяем сколько уже скачано
    existing = 0
    try:
        with open(OUT) as f:
            existing = sum(1 for _ in f)
    except FileNotFoundError:
        pass

    # Получаем totalResults
    r = client.get("https://services.nvd.nist.gov/rest/json/cves/2.0",
                   params={"resultsPerPage": 1, "startIndex": 0})
    total = r.json().get("totalResults", 0)
    print(f"Total NVD CVEs: {total} | уже скачано: {existing}")

    if existing >= total:
        print("Всё скачано!")
        return

    start_index = existing
    batch_size = 2000
    t0 = time.time()
    total_written = 0

    with open(OUT, "a") as f:
        while start_index < total:
            try:
                r = client.get(
                    "https://services.nvd.nist.gov/rest/json/cves/2.0",
                    params={"resultsPerPage": batch_size, "startIndex": start_index},
                    timeout=30)
                if r.status_code == 429:
                    print(f"  429, жду 30с (index={start_index})")
                    time.sleep(30)
                    continue
                if r.status_code != 200:
                    print(f"  HTTP {r.status_code}, жду 10с")
                    time.sleep(10)
                    continue

                data = r.json()
                vulns = data.get("vulnerabilities", [])
                if not vulns:
                    break

                for item in vulns:
                    cve = item.get("cve", {})
                    cve_id = cve.get("id", "")
                    if not cve_id:
                        continue

                    # Извлекаем всё нужное
                    entry = {
                        "id": cve_id,
                        "published": cve.get("published", ""),
                        "modified": cve.get("lastModified", ""),
                        "status": cve.get("vulnStatus", ""),
                        "descriptions": {},
                        "cwes": [],
                        "cvss_v3": None,
                        "cvss_v2": None,
                        "refs": [],
                    }

                    for desc in cve.get("descriptions", []):
                        entry["descriptions"][desc.get("lang", "en")] = desc.get("value", "")[:2000]

                    for w in cve.get("weaknesses", []):
                        for d in w.get("description", []):
                            val = d.get("value", "")
                            if val.startswith("CWE-") and val not in ("NVD-CWE-Other", "NVD-CWE-noinfo"):
                                entry["cwes"].append(val)

                    metrics = cve.get("metrics", {})
                    for cvss_ver in ["cvssMetricV31", "cvssMetricV30", "cvssMetricV2"]:
                        if cvss_ver in metrics:
                            for m in metrics[cvss_ver]:
                                d = m.get("cvssData", {})
                                entry["cvss_v3" if "V3" in cvss_ver else "cvss_v2"] = {
                                    "base_score": d.get("baseScore"),
                                    "vector": d.get("vectorString", ""),
                                }
                                break

                    for ref in cve.get("references", []):
                        entry["refs"].append(ref.get("url", ""))

                    f.write(json.dumps(entry, ensure_ascii=False) + "\n")
                    total_written += 1

                start_index += len(vulns)
                elapsed = time.time() - t0
                rate = total_written / elapsed if elapsed else 0
                eta = (total - start_index) / (rate if rate else 1) / 60
                print(f"  {start_index}/{total} (+{len(vulns)}) total={total_written} "
                      f"({rate:.0f}/с ETA {eta:.0f}м)", flush=True)

                # Rate limit: 50 req / 30s
                time.sleep(0.7)

            except httpx.TimeoutException:
                print("  timeout, жду 10с")
                time.sleep(10)
            except Exception as e:
                print(f"  err: {type(e).__name__}: {e}")
                time.sleep(10)

    print(f"\nЗАВЕРШЕНО: {total_written} CVE записано в {OUT}")


if __name__ == "__main__":
    main()
