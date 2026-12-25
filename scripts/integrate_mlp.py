#!/usr/bin/env python3
"""Интеграция MLP v3 в боевой конвейер: классифицирует все 190K items."""
import json
import sqlite3
import sys
from collections import Counter

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

sys.path.insert(0, "/opt/zophiel")

DB = "/opt/zophiel/data/zophiel.db"
MODEL_PATH = "/opt/zophiel/models/mlp_v3_best.pth"


class ResBlock(nn.Module):
    def __init__(self, dim, dropout):
        super().__init__()
        self.fc = nn.Linear(dim, dim)
        self.norm = nn.LayerNorm(dim)
        self.drop = nn.Dropout(dropout)

    def forward(self, x):
        return self.norm(x + self.drop(F.gelu(self.fc(x))))


class MLPv3(nn.Module):
    def __init__(self, input_dim=384, hidden=512, n_classes=4, dropout=0.2):
        super().__init__()
        self.input_proj = nn.Sequential(
            nn.Linear(input_dim, hidden), nn.LayerNorm(hidden),
            nn.GELU(), nn.Dropout(dropout))
        self.res1 = ResBlock(hidden, dropout)
        self.res2 = ResBlock(hidden, dropout)
        self.head = nn.Sequential(
            nn.Linear(hidden, hidden // 2), nn.GELU(),
            nn.Dropout(dropout), nn.Linear(hidden // 2, n_classes))

    def forward(self, x):
        x = self.input_proj(x)
        x = self.res1(x)
        x = self.res2(x)
        return self.head(x)


def main():
    checkpoint = torch.load(MODEL_PATH, map_location="cpu")
    classes = checkpoint["classes"]
    model = MLPv3()
    model.load_state_dict(checkpoint["state_dict"])
    model.eval()
    n_params = sum(p.numel() for p in model.parameters())
    print(f"MLP v3 загружен: {n_params} параметров, классы: {classes}")

    conn = sqlite3.connect(DB, timeout=120)
    # Добавляем колонки если нет
    cols = [r[1] for r in conn.execute("PRAGMA table_info(items)").fetchall()]
    if "mlp_class" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN mlp_class TEXT DEFAULT NULL")
    if "mlp_conf" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN mlp_conf REAL DEFAULT NULL")
    conn.commit()

    rows = conn.execute(
        "SELECT id, vector FROM items WHERE vector IS NOT NULL").fetchall()
    print(f"Классифицирую {len(rows)} items...")

    BATCH = 512
    count = 0
    for batch_start in range(0, len(rows), BATCH):
        batch = rows[batch_start:batch_start + BATCH]
        vecs = []
        for r in batch:
            v = np.frombuffer(r[1], dtype=np.float16).astype(np.float32)
            vecs.append(v / (np.linalg.norm(v) or 1))
        X = np.array(vecs, dtype=np.float32)
        with torch.no_grad():
            out = model(torch.tensor(X))
            probs = torch.nn.functional.softmax(out, dim=1)
            confs, preds = probs.max(dim=1)
        for idx, r in enumerate(batch):
            cls = classes[preds[idx].item()]
            conf = confs[idx].item()
            conn.execute("UPDATE items SET mlp_class = ?, mlp_conf = ? WHERE id = ?",
                         (cls, conf, r[0]))
        count += len(batch)
        if count % 20000 == 0:
            conn.commit()
            print(f"  {count}/{len(rows)}", flush=True)

    conn.commit()

    # Статистика
    dist = Counter(r[0] for r in conn.execute(
        "SELECT mlp_class FROM items WHERE mlp_class IS NOT NULL"))
    print("\n=== РАСПРЕДЕЛЕНИЕ mlp_class ===")
    for cls, n in dist.most_common():
        print(f"  {cls:<25} {n}")

    conf_dist = conn.execute(
        "SELECT CASE WHEN mlp_conf >= 0.9 THEN 'high' "
        "WHEN mlp_conf >= 0.8 THEN 'medium' "
        "WHEN mlp_conf >= 0.7 THEN 'low' ELSE 'very_low' END as bucket, "
        "COUNT(*) FROM items WHERE mlp_conf IS NOT NULL "
        "GROUP BY bucket ORDER BY bucket DESC").fetchall()
    print("\n=== CONFIDENCE DISTRIBUTION ===")
    for r in conf_dist:
        print(f"  {r[0]:<10} {r[1]}")

    print("\n=== ИНТЕГРАЦИЯ ЗАВЕРШЕНА ===")
    conn.close()


if __name__ == "__main__":
    main()
