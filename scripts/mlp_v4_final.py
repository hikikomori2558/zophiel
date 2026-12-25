#!/usr/bin/env python3
"""Финальное обучение MLP v4 (hidden=1536, 6.5M params) на ВСЁМ датасете.
Данные: NVD embedded (все 306K+) + GHSA + экспертные отчёты.
Запускается ПОСЛЕ embed_all_remaining.py."""
import json
import math
import sys
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from sklearn.metrics import f1_score, accuracy_score, classification_report

sys.path.insert(0, "/opt/zophiel")

CLASSES = ["ai_agent_trust", "infrastructure", "technical_boundary", "trust_boundary"]
CLS_TO_IDX = {c: i for i, c in enumerate(CLASSES)}
DB = "/opt/zophiel/data/zophiel.db"
OUT = "/opt/zophiel/models/mlp_v4_final.pth"
LOG = "/var/log/zophiel_mlp_v4_final.log"


class FocalLoss(nn.Module):
    def __init__(self, alpha=None, gamma=2.0, label_smoothing=0.1):
        super().__init__()
        self.gamma = gamma
        self.alpha = alpha
        self.ls = label_smoothing

    def forward(self, inputs, targets):
        n_cls = inputs.size(1)
        one_hot = F.one_hot(targets, n_cls).float()
        smooth = one_hot * (1 - self.ls) + self.ls / n_cls
        log_pt = F.log_softmax(inputs, dim=1)
        ce = -(smooth * log_pt).sum(dim=1)
        pt = torch.exp(-ce)
        if self.alpha is not None:
            ce = self.alpha[targets] * ce
        return ((1 - pt) ** self.gamma * ce).mean()


class ResBlock(nn.Module):
    def __init__(self, dim, drop):
        super().__init__()
        self.fc = nn.Linear(dim, dim)
        self.norm = nn.LayerNorm(dim)
        self.drop = nn.Dropout(drop)

    def forward(self, x):
        return self.norm(x + self.drop(F.gelu(self.fc(x))))


class BigMLP(nn.Module):
    def __init__(self, input_dim=384, hidden=1536, n_classes=4, dropout=0.2):
        super().__init__()
        self.input_proj = nn.Sequential(
            nn.Linear(input_dim, hidden), nn.LayerNorm(hidden),
            nn.GELU(), nn.Dropout(dropout))
        self.res1 = ResBlock(hidden, dropout)
        self.res2 = ResBlock(hidden, dropout)
        self.mid = nn.Sequential(
            nn.Linear(hidden, hidden // 2), nn.LayerNorm(hidden // 2),
            nn.GELU(), nn.Dropout(dropout))
        self.head = nn.Sequential(
            nn.Linear(hidden // 2, n_classes))

    def forward(self, x):
        x = self.input_proj(x)
        x = self.res1(x)
        x = self.res2(x)
        x = self.mid(x)
        return self.head(x)


def main():
    device = torch.device("cpu")
    torch.manual_seed(42)
    np.random.seed(42)

    # === Загрузка всех данных ===
    # 1) NVD embedded
    X_nvd, y_nvd = [], []
    for line in open("/opt/zophiel/data/nvd_desc_embedded.jsonl"):
        d = json.loads(line)
        v = np.array(d["vector"], dtype=np.float32)
        cls = d.get("collapsed_class", "")
        idx = CLS_TO_IDX.get(cls, -1)
        if idx >= 0:
            X_nvd.append(v / (np.linalg.norm(v) or 1))
            y_nvd.append(idx)
    X_nvd = np.array(X_nvd, dtype=np.float32)
    y_nvd = np.array(y_nvd)
    print(f"NVD embedded: {len(X_nvd)}", flush=True)

    # 2) Экспертные отчёты
    try:
        X_exp, y_exp = [], []
        for line in open("/opt/zophiel/data/ml/expert_embedded.jsonl"):
            d = json.loads(line)
            v = np.array(d["vector"], dtype=np.float32)
            cls = d.get("collapsed_class", "")
            idx = CLS_TO_IDX.get(cls, -1)
            if idx >= 0:
                X_exp.append(v / (np.linalg.norm(v) or 1))
                y_exp.append(idx)
        X_exp = np.array(X_exp, dtype=np.float32)
        y_exp = np.array(y_exp)
        print(f"Expert reports: {len(X_exp)}", flush=True)
    except Exception:
        X_exp = np.zeros((0, 384), dtype=np.float32)
        y_exp = np.zeros(0, dtype=np.int64)
        print("Expert reports: 0 (нет данных)")

    # 3) Объединяем
    X = np.concatenate([X_nvd, X_exp])
    y = np.concatenate([y_nvd, y_exp])
    print(f"TOTAL: {len(X)} items, {len(CLASSES)} классов", flush=True)

    from collections import Counter
    for cls, n in Counter([CLASSES[i] for i in y]).most_common():
        print(f"  {cls:<25} {n}", flush=True)

    # Split
    perm = np.random.permutation(len(X))
    split = int(len(X) * 0.8)
    train_idx, val_idx = perm[:split], perm[split:]
    print(f"Train: {len(train_idx)} | Val: {len(val_idx)}", flush=True)

    X_t = torch.tensor(X[train_idx], device=device)
    y_t = torch.tensor(y[train_idx], device=device)
    X_v = torch.tensor(X[val_idx], device=device)
    y_v = torch.tensor(y[val_idx], device=device)

    # Focal loss + class weights
    class_counts = np.bincount(y[train_idx], minlength=len(CLASSES))
    class_weights = len(train_idx) / (len(CLASSES) * class_counts + 1)
    alpha = torch.tensor(class_weights, dtype=torch.float32, device=device)
    criterion = FocalLoss(alpha=alpha, gamma=2.0, label_smoothing=0.1)

    model = BigMLP(input_dim=384, hidden=1536, n_classes=len(CLASSES),
                   dropout=0.2).to(device)
    param_count = sum(p.numel() for p in model.parameters())
    print(f"Модель: {param_count} параметров ({param_count/1e6:.1f}M)", flush=True)

    optimizer = torch.optim.AdamW(model.parameters(), lr=1e-3, weight_decay=1e-4)
    steps_per_epoch = len(train_idx) // 512 + 1
    scheduler = torch.optim.lr_scheduler.OneCycleLR(
        optimizer, max_lr=5e-3, total_steps=300 * steps_per_epoch)

    # Обучение
    best_f1 = 0
    best_state = None
    from sklearn.metrics import f1_score, accuracy_score, classification_report

    for epoch in range(300):
        model.train()
        perm = torch.randperm(len(X_t), device=device)
        total_loss = 0
        n_batches = 0
        for bs in range(0, len(perm), 512):
            idx = perm[bs:bs + 512]
            xb, yb = X_t[idx], y_t[idx]
            # mixup
            lam = np.random.beta(0.2, 0.2)
            shuf = torch.randperm(len(xb), device=device)
            xb = lam * xb + (1 - lam) * xb[shuf]
            optimizer.zero_grad()
            out = model(xb)
            loss = lam * criterion(out, yb) + (1 - lam) * criterion(out, yb[shuf])
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            optimizer.step()
            scheduler.step()
            total_loss += loss.item()
            n_batches += 1

        if (epoch + 1) % 20 == 0 or epoch == 0:
            model.eval()
            with torch.no_grad():
                val_out = model(X_v)
                val_pred = val_out.argmax(dim=1).cpu().numpy()
                val_true = y_v.cpu().numpy()
                f1 = f1_score(val_true, val_pred, average="macro")
                acc = accuracy_score(val_true, val_pred)
                print(f"  ep {epoch+1}/300 F1={f1:.4f} acc={acc:.4f}", flush=True)
                if f1 > best_f1:
                    best_f1 = f1
                    best_state = {k: v.cpu().clone() for k, v in model.state_dict().items()}
                    # сохраняем checkpoint сразу
                    torch.save({"state_dict": best_state, "classes": CLASSES,
                                "metrics": {"macro_f1": best_f1, "epoch": epoch+1}},
                               OUT)

    # Финал
    if best_state:
        model.load_state_dict(best_state)
    model.eval()
    with torch.no_grad():
        val_out = model(X_v)
        val_pred = val_out.argmax(dim=1).cpu().numpy()

    f1_macro = f1_score(y_v.cpu().numpy(), val_pred, average="macro")
    acc = accuracy_score(y_v.cpu().numpy(), val_pred)

    print(f"\n=== ФИНАЛ ===", flush=True)
    print(f"macro-F1: {f1_macro:.4f}", flush=True)
    print(f"accuracy: {acc:.4f}", flush=True)
    print(classification_report(y_v.cpu().numpy(), val_pred,
                                target_names=CLASSES, zero_division=0), flush=True)

    # Ворота
    g1_1 = f1_macro >= 0.75
    f1_per = f1_score(y_v.cpu().numpy(), val_pred, average=None)
    g1_2 = all(f >= 0.40 for f in f1_per)
    print(f"\n=== ВОРОТА G1 ===", flush=True)
    print(f"  G1-1 macro-F1 >= 0.75: {f1_macro:.4f} {'PASS' if g1_1 else 'FAIL'}", flush=True)
    print(f"  G1-2 worst-class >= 0.40: {min(f1_per):.4f} {'PASS' if g1_2 else 'FAIL'}", flush=True)
    print(f"\nВЕРДИКТ: {'ПРИНЯТО' if g1_1 and g1_2 else 'ОТКЛОНЕНО'}", flush=True)

    # Обновляем registry
    try:
        reg = json.load(open("/opt/zophiel/models/registry.json"))
        reg["models"].append({
            "version": 5,
            "type": "mlp_v4_final",
            "params": param_count,
            "val_f1": round(f1_macro, 4),
            "accuracy": round(acc, 4),
            "data_size": len(X),
            "status": "accepted" if g1_1 and g1_2 else "rejected",
        })
        json.dump(reg, open("/opt/zophiel/models/registry.json", "w"), indent=1)
        print("Registry обновлён", flush=True)
    except Exception as e:
        print(f"registry err: {e}")

    with open(LOG, "a") as f:
        f.write(f"\n{time.strftime('%FT%TZ')} ФИНАЛ: F1={f1_macro:.4f} acc={acc:.4f} "
                f"model={param_count} ПРИНЯТО={g1_1 and g1_2}\n")


if __name__ == "__main__":
    main()
