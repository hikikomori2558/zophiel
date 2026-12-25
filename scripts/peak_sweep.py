#!/usr/bin/env python3
"""Поиск пиковой модели: параметрический sweep на всех 246K данных.
Находит точку где рост параметров перестаёт приносить F1."""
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


class ResBlock(nn.Module):
    def __init__(self, dim, drop):
        super().__init__()
        self.fc = nn.Linear(dim, dim)
        self.norm = nn.LayerNorm(dim)
        self.drop = nn.Dropout(drop)

    def forward(self, x):
        return self.norm(x + self.drop(F.gelu(self.fc(x))))


class ScalableMLP(nn.Module):
    def __init__(self, input_dim=384, hidden=512, n_classes=4, dropout=0.2, n_res=2):
        super().__init__()
        self.input_proj = nn.Sequential(
            nn.Linear(input_dim, hidden), nn.LayerNorm(hidden),
            nn.GELU(), nn.Dropout(dropout))
        self.res_blocks = nn.ModuleList([ResBlock(hidden, dropout) for _ in range(n_res)])
        self.mid = nn.Sequential(
            nn.Linear(hidden, hidden // 2), nn.LayerNorm(hidden // 2),
            nn.GELU(), nn.Dropout(dropout))
        self.head = nn.Sequential(
            nn.Linear(hidden // 2, n_classes))

    def forward(self, x):
        x = self.input_proj(x)
        for block in self.res_blocks:
            x = block(x)
        x = self.mid(x)
        return self.head(x)


def count_params(model):
    return sum(p.numel() for p in model.parameters())


def train_and_eval(hidden, n_res, dropout, lr, epochs, X_train, y_train, X_val, y_val, device):
    torch.manual_seed(42)
    model = ScalableMLP(hidden=hidden, n_res=n_res, dropout=dropout).to(device)
    n_params = count_params(model)

    # Class weights
    class_counts = np.bincount(y_train, minlength=len(CLASSES))
    class_weights = len(y_train) / (len(CLASSES) * class_counts + 1)
    alpha = torch.tensor(class_weights, dtype=torch.float32, device=device)

    criterion = FocalLoss(alpha=alpha, gamma=2.0, label_smoothing=0.1)
    optimizer = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-4)
    steps_per_epoch = len(X_train) // 256 + 1
    scheduler = torch.optim.lr_scheduler.OneCycleLR(
        optimizer, max_lr=lr * 3, total_steps=epochs * steps_per_epoch)

    best_f1 = 0
    best_state = None

    for epoch in range(epochs):
        model.train()
        perm = torch.randperm(len(X_train), device=device)
        for bs in range(0, len(perm), 256):
            idx = perm[bs:bs + 256]
            xb, yb = X_train[idx], y_train[idx]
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

        if (epoch + 1) % 20 == 0 or epoch == 0:
            model.eval()
            with torch.no_grad():
                val_pred = model(X_val).argmax(dim=1).cpu().numpy()
            f1 = f1_score(y_val, val_pred, average="macro")
            if f1 > best_f1:
                best_f1 = f1
                best_state = {k: v.cpu().clone() for k, v in model.state_dict().items()}

            if (epoch + 1) % 60 == 0:
                print(f"    ep {epoch+1}/{epochs} F1={f1:.4f} best={best_f1:.4f}", flush=True)

    # Load best
    if best_state:
        model.load_state_dict(best_state)
    model.eval()
    with torch.no_grad():
        val_pred = model(X_val).argmax(dim=1).cpu().numpy()

    f1_macro = f1_score(y_val, val_pred, average="macro")
    acc = accuracy_score(y_val, val_pred)
    f1_per = f1_score(y_val, val_pred, average=None)

    return {
        "hidden": hidden, "n_res": n_res, "params": n_params,
        "macro_f1": round(f1_macro, 4), "accuracy": round(acc, 4),
        "worst_f1": round(min(f1_per), 4),
        "f1_per": [round(f, 4) for f in f1_per],
        "best_state": best_state,
    }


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


def main():
    device = torch.device("cpu")
    torch.manual_seed(42)
    np.random.seed(42)

    # Загружаем все 246K данных
    X, y = [], []
    for line in open("/opt/zophiel/data/nvd_desc_embedded.jsonl"):
        d = json.loads(line)
        v = np.array(d["vector"], dtype=np.float32)
        X.append(v / (np.linalg.norm(v) or 1))
        y.append(d["collapsed_class"])

    cls_to_idx = {c: i for i, c in enumerate(CLASSES)}
    y_idx = np.array([cls_to_idx.get(l, -1) for l in y])
    mask = y_idx >= 0
    X = np.array(X)[mask]
    y_idx = y_idx[mask]
    print(f"Всего данных: {len(X)} items, {len(CLASSES)} классов", flush=True)

    # Temporal split
    perm = np.random.permutation(len(X))
    split = int(len(X) * 0.8)
    train_idx, val_idx = perm[:split], perm[split:]
    X_train = torch.tensor(X[train_idx], device=device)
    y_train = torch.tensor(y_idx[train_idx], device=device)
    X_val = torch.tensor(X[val_idx], device=device)
    y_val = torch.tensor(y_idx[val_idx], device=device)
    print(f"Train: {len(train_idx)} | Val: {len(val_idx)}", flush=True)

    # === ПАРАМЕТРИЧЕСКИЙ SWEEP ===
    # От малого к большому, ищем где F1 перестаёт расти
    SWEEP = [
        {"hidden": 128, "n_res": 2, "label": "~150K params"},
        {"hidden": 256, "n_res": 2, "label": "~475K params"},
        {"hidden": 512, "n_res": 2, "label": "~858K params (текущий v3)"},
        {"hidden": 768, "n_res": 2, "label": "~1.3M params"},
        {"hidden": 1024, "n_res": 2, "label": "~1.7M params"},
        {"hidden": 1536, "n_res": 2, "label": "~3.9M params"},
        {"hidden": 2048, "n_res": 2, "label": "~6.9M params"},
        {"hidden": 4096, "n_res": 2, "label": "~27M params"},
    ]

    results = []
    for cfg in SWEEP:
        t0 = time.time()
        print(f"\n=== hidden={cfg['hidden']} ({cfg['label']}) ===", flush=True)
        r = train_and_eval(
            hidden=cfg["hidden"], n_res=cfg["n_res"], dropout=0.2,
            lr=3e-4, epochs=200,
            X_train=X_train, y_train=y_train,
            X_val=X_val, y_val=y_val, device=device)
        elapsed = time.time() - t0
        r["label"] = cfg["label"]
        r["time_min"] = round(elapsed / 60, 1)
        results.append(r)
        print(f"  → params={r['params']} F1={r['macro_f1']} acc={r['accuracy']} "
              f"worst={r['worst_f1']} ({r['time_min']} мин)", flush=True)

    # === ИТОГИ SWEEP ===
    print(f"\n{'='*80}")
    print(f"{'ПАРАМЕТРЫ':<12} {'macro-F1':<10} {'accuracy':<10} {'worst':<8} {'Время':<8}")
    print(f"{'-'*80}")
    for r in sorted(results, key=lambda x: x["params"]):
        print(f"{r['params']:<12} {r['macro_f1']:<10} {r['accuracy']:<10} "
              f"{r['worst_f1']:<8} {r['time_min']}м")

    # Найти пик: последний размер где F1 улучшился ≥0.005
    sorted_by_params = sorted(results, key=lambda x: x["params"])
    peak = sorted_by_params[0]
    for i in range(1, len(sorted_by_params)):
        prev_f1 = sorted_by_params[i-1]["macro_f1"]
        curr_f1 = sorted_by_params[i]["macro_f1"]
        if curr_f1 > prev_f1 + 0.005:  # значимое улучшение
            peak = sorted_by_params[i]
        elif curr_f1 < prev_f1:  # начало деградации
            print(f"\nПИК НАЙДЕН: {sorted_by_params[i-1]['params']} параметров "
                  f"(F1={prev_f1:.4f}) — далее деградация")
            break

    print(f"\n{'='*80}")
    print(f"ПИКОВАЯ МОДЕЛЬ: {peak['params']} параметров, F1={peak['macro_f1']}")
    print(f"СЛЕДУЮЩИЙ РАЗМЕР: {sorted_by_params[sorted_by_params.index(peak)+1]['params'] if sorted_by_params.index(peak)+1 < len(sorted_by_params) else 'N/A'}")

    # Сохраняем результаты sweep
    sweep_data = []
    for r in results:
        sweep_data.append({k: v for k, v in r.items() if k != "best_state"})
    with open("/opt/zophiel/data/ml_sweep_results.json", "w") as f:
        json.dump(sweep_data, f, indent=1)
    print("Sweep results сохранены: data/ml_sweep_results.json")

    # Сохраняем пиковую модель
    peak_model_path = f"/opt/zophiel/models/mlp_peak_{peak['params']}.pth"
    torch.save({"state_dict": peak["best_state"], "classes": CLASSES,
                "hidden": peak["hidden"], "n_res": peak["n_res"],
                "params": peak["params"],
                "metrics": {"macro_f1": peak["macro_f1"], "accuracy": peak["accuracy"]}},
               peak_model_path)
    print(f"Пиковая модель сохранена: {peak_model_path}")

    # Сохраняем все модели для компрессии
    for r in results:
        if r.get("best_state"):
            path = f"/opt/zophiel/models/sweep_{r['params']}.pth"
            torch.save({"state_dict": r["best_state"], "classes": CLASSES,
                        "hidden": r["hidden"], "n_res": r["n_res"]}, path)


if __name__ == "__main__":
    main()
