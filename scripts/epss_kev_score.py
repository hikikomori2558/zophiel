#!/usr/bin/env python3
"""Скоринг горячих CVE моделью EPSS→KEV."""
import json
import math
import sqlite3
import sys

import torch
import torch.nn as nn

sys.path.insert(0, "/opt/zophiel")
DB = "/opt/zophiel/data/zophiel.db"

checkpoint = torch.load("/opt/zophiel/models/epss_kev_v1.pth",
                        map_location="cpu", weights_only=False)
input_dim = checkpoint["input_dim"]


class EPSSPredictor(nn.Module):
    def __init__(self, input_dim=8, hidden=64):
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(input_dim, hidden), nn.LayerNorm(hidden),
            nn.GELU(), nn.Dropout(0.3),
            nn.Linear(hidden, hidden // 2), nn.GELU(), nn.Dropout(0.2),
            nn.Linear(hidden // 2, 1))

    def forward(self, x):
        return self.net(x).squeeze(-1)


model = EPSSPredictor(input_dim=input_dim)
model.load_state_dict(checkpoint["state_dict"])
model.eval()

cvss_map = {}
for line in open("/opt/zophiel/data/mitre/nvd_full_dump.jsonl"):
    e = json.loads(line)
    if e.get("cvss_v3") and e["cvss_v3"].get("base_score"):
        cvss_map[e["id"]] = e["cvss_v3"]["base_score"]

conn = sqlite3.connect(DB)
conn.row_factory = sqlite3.Row
results = []
for r in conn.execute(
    "SELECT cve, epss, epss_delta FROM cve_facts "
    "WHERE epss >= 0.3 AND kev_date IS NULL AND epss IS NOT NULL "
    "ORDER BY epss DESC LIMIT 1000"):
    cve = r["cve"]
    epss = r["epss"] or 0
    delta = r["epss_delta"] or 0
    cvss = cvss_map.get(r["cve"], 5.0)
    feats = [
        epss, delta or 0, math.log(1 + epss), math.sqrt(epss),
        1.0 if epss >= 0.5 else 0, 1.0 if epss >= 0.9 else 0,
        epss * cvss / 10.0, cvss / 10.0
    ]
    X = torch.tensor([feats], dtype=torch.float32)
    with torch.no_grad():
        score = torch.sigmoid(model(X)).item()
    results.append((cve, epss, cvss, score))

results.sort(key=lambda x: -x[3])
print("=== ТОП-20: ПРЕДСКАЗАНИЕ ВХОДА В KEV ===")
for cve, epss, cvss, score in results[:20]:
    risk = "CRIT" if score > 0.8 else "HIGH" if score > 0.5 else "MED"
    print(f"  {cve:<20} EPSS={epss:.3f} CVSS={cvss:.1f} KEV_prob={score:.4f} [{risk}]")

high_count = sum(1 for r in results if r[3] > 0.5)
crit_count = sum(1 for r in results if r[3] > 0.8)
print(f"\nВсего оценено: {len(results)} | >0.5: {high_count} | >0.8: {crit_count}")

import datetime
now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
with open("/opt/zophiel/data/hot_feed.jsonl", "a") as f:
    for cve, epss, cvss, score in results[:50]:
        if score > 0.5:
            f.write(json.dumps({
                "ts": now, "cve": cve, "stage": 4,
                "stage_name": "PRE-EXPLOITED",
                "epss": epss, "cvss": cvss,
                "kev_probability": round(score, 4),
                "detail": "Модель 2a: вероятность KEV {:.0%} за 14 дней".format(score)
            }, ensure_ascii=False) + "\n")
print("Топ-50 в hot_feed.jsonl")
