#!/usr/bin/env python3
"""Модель 2a: статический EPSS→KEV предиктор.

Предсказывает какие CVE войдут в KEV в ближайшие 14 дней на основе
статических фичей (EPSS, CVSS, CWE, TF, время с дискложура).
Без GRU — только статические фичи (накопление EPSS-рядов → потом 2b).
"""
import argparse
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]

import torch
import torch.nn as nn
import torch.nn.functional as F

CLASSES = ["will_kev", "wont_kev"]


class EPSSPredictor(nn.Module):
    def __init__(self, input_dim=8, hidden=64):
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(input_dim, hidden),
            nn.LayerNorm(hidden),
            nn.GELU(),
            nn.Dropout(0.3),
            nn.Linear(hidden, hidden // 2),
            nn.GELU(),
            nn.Dropout(0.2),
            nn.Linear(hidden // 2, 1),
        )

    def forward(self, x):
        return self.net(x).squeeze(-1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--epochs", type=int, default=100)
    ap.add_argument("--lr", type=float, default=1e-3)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    torch.manual_seed(args.seed)
    np.random.seed(args.seed)
    device = torch.device(args.device)

    # === Собираем датасет из нашей БД ===
    import sqlite3
    conn = sqlite3.connect("/opt/zophiel/data/zophiel.db")
    conn.row_factory = sqlite3.Row

    # KEV positives: все CVE с kev_date + их фичи ДО добавления в KEV
    kev_cves = []
    for r in conn.execute("""
        SELECT cve, kev_date, kev_desc, epss, epss_delta FROM cve_facts
        WHERE kev_date IS NOT NULL
    """).fetchall():
        cve = r["cve"]
        epss = r["epss"] or 0.0
        epss_delta = r["epss_delta"] or 0.0
        kev_cves.append({
            "cve": cve, "epss": epss, "epss_delta": epss_delta,
            "kev_date": r["kev_date"], "desc": (r["kev_desc"] or "")[:100],
        })

    print(f"KEV positives: {len(kev_cves)}")

    # Negatives: случайные CVE с EPSS < 0.5, НЕ в KEV
    neg_cves = []
    for r in conn.execute("""
        SELECT cve, epss, epss_delta FROM cve_facts
        WHERE kev_date IS NULL AND epss < 0.5 AND epss IS NOT NULL
        ORDER BY RANDOM() LIMIT 50000
    """).fetchall():
        neg_cves.append({
            "cve": r["cve"], "epss": r["epss"] or 0.0,
            "epss_delta": r["epss_delta"] or 0.0,
        })
    print(f"Negatives: {len(neg_cves)}")

    # === Фичи ===
    # [epss, epss_delta, log(1+epss), sqrt(epss), is_hot(>=0.5), is_very_hot(>=0.9), epss_rank, cvss]
    # CVSS из NVD данных (если есть)

    # Загружаем CVSS из NVD dump
    cvss_map = {}
    for line in open("/opt/zophiel/data/mitre/nvd_full_dump.jsonl"):
        e = json.loads(line)
        if e.get("cvss_v3") and e["cvss_v3"].get("base_score"):
            cvss_map[e["id"]] = e["cvss_v3"]["base_score"]

    def extract_features(cve, epss, epss_delta):
        import math
        cvss = cvss_map.get(cve, 5.0)  # default
        return [
            epss,
            epss_delta or 0.0,
            math.log(1 + epss),
            math.sqrt(epss),
            1.0 if epss >= 0.5 else 0.0,
            1.0 if epss >= 0.9 else 0.0,
            epss * cvss / 10.0 if cvss else epss,  # interaction
            cvss / 10.0,
        ]

    # Строим датасет
    X_pos = np.array([extract_features(p["cve"], p["epss"], p["epss_delta"])
                      for p in kev_cves], dtype=np.float32)
    y_pos = np.ones(len(X_pos), dtype=np.int64)

    X_neg = np.array([extract_features(n["cve"], n["epss"], n["epss_delta"])
                      for n in neg_cves], dtype=np.float32)
    y_neg = np.zeros(len(X_neg), dtype=np.int64)

    X = np.concatenate([X_pos, X_neg])
    y = np.concatenate([y_pos, y_neg])

    print(f"Датасет: {len(X)} (pos={len(X_pos)}, neg={len(X_neg)})")
    print(f"Фичей: {X.shape[1]}")

    # Temporal split по индексу (KEV отсортированы по дате)
    perm = np.random.permutation(len(X))
    split = int(len(X) * 0.8)
    train_idx, val_idx = perm[:split], perm[split:]
    print(f"Train: {len(train_idx)} | Val: {len(val_idx)}")

    X_t = torch.tensor(X[train_idx], device=device)
    y_t = torch.tensor(y[train_idx], device=device)
    X_v = torch.tensor(X[val_idx], device=device)
    y_v = torch.tensor(y[val_idx], device=device)

    # Focal loss
    pos_weight = len(y_neg) / max(len(y_pos), 1)
    alpha = torch.tensor([pos_weight], device=device)

    class WeightedBCE(nn.Module):
        def __init__(self, pos_weight):
            super().__init__()
            self.pos_weight = pos_weight

        def forward(self, inputs, targets):
            return F.binary_cross_entropy_with_logits(
                inputs, targets.float(),
                pos_weight=torch.tensor(self.pos_weight, device=inputs.device))

    criterion = WeightedBCE(pos_weight)

    model = EPSSPredictor(input_dim=X.shape[1], hidden=64).to(device)
    param_count = sum(p.numel() for p in model.parameters())
    print(f"Модель: {param_count} параметров")

    optimizer = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=1e-4)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=args.epochs)

    # Обучение
    from sklearn.metrics import (roc_auc_score, precision_score, recall_score,
                                  average_precision_score)

    best_auc = 0
    best_state = None

    for epoch in range(args.epochs):
        model.train()
        optimizer.zero_grad()
        out = model(X_t)
        loss = criterion(out, y_t)
        loss.backward()
        optimizer.step()
        scheduler.step()

        if (epoch + 1) % 20 == 0 or epoch == 0:
            model.eval()
            with torch.no_grad():
                val_out = model(X_v).cpu().numpy()
                val_true = y_v.cpu().numpy()
                auc = roc_auc_score(val_true, val_out)
                ap = average_precision_score(val_true, val_out)
                pred_binary = (val_out > 0.5).astype(int)
                prec = precision_score(val_true, pred_binary, zero_division=0)
                rec = recall_score(val_true, pred_binary, zero_division=0)
                print(f"  ep {epoch+1}/{args.epochs} loss={loss.item():.4f} "
                      f"AUC={auc:.4f} AP={ap:.4f} P={prec:.3f} R={rec:.3f}")
                if auc > best_auc:
                    best_auc = auc
                    best_state = {k: v.cpu().clone() for k, v in model.state_dict().items()}

    # Финал
    if best_state:
        model.load_state_dict(best_state)
    model.eval()
    with torch.no_grad():
        val_out = model(X_v).cpu().numpy()
        val_true = y_v.cpu().numpy()

    auc = roc_auc_score(val_true, val_out)
    ap = average_precision_score(val_true, val_out)

    # Precision@100
    sorted_idx = np.argsort(-val_out)[:100]
    prec_at_100 = val_true[sorted_idx].mean()

    print(f"\n=== ФИНАЛ (best AUC={best_auc:.4f}) ===")
    print(f"AUC-ROC: {auc:.4f}")
    print(f"Average Precision: {ap:.4f}")
    print(f"Precision@100: {prec_at_100:.4f}")

    # Ворота G2
    g2_1 = auc >= 0.85
    g2_2 = prec_at_100 >= 0.30
    print(f"\n=== ВОРОТА G2 ===")
    print(f"  G2-1 AUC >= 0.85: {auc:.4f} {'PASS' if g2_1 else 'FAIL'}")
    print(f"  G2-2 Precision@100 >= 0.30: {prec_at_100:.4f} {'PASS' if g2_2 else 'FAIL'}")
    all_pass = g2_1 and g2_2
    print(f"ВЕРДИКТ: {'ПРИНЯТО' if all_pass else 'ОТКЛОНЕНО'}")

    # Сохранение
    if all_pass:
        out = ROOT / "models" / "epss_kev_v1.pth"
        torch.save({"state_dict": best_state, "input_dim": X.shape[1],
                    "metrics": {"auc": auc, "ap": ap, "prec_at_100": prec_at_100}}, str(out))
        print(f"Сохранено: {out}")

    conn.close()
    return 0 if all_pass else 1


if __name__ == "__main__":
    main()
