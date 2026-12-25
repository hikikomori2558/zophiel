#!/usr/bin/env python3
"""Hyperparameter sweep + все трюки: MLP с ResNet, attention, mixup, SWA, label smoothing.
Тестирует конфигурации и возвращает лучшую."""
import argparse
import itertools
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]

import torch
import torch.nn as nn
import torch.nn.functional as F

CLASSES = ["ai_agent_trust", "infrastructure", "technical_boundary", "trust_boundary"]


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
        self.bn = nn.BatchNorm1d(dim)
        self.drop = nn.Dropout(drop)

    def forward(self, x):
        return self.bn(x + self.drop(F.gelu(self.fc(x))))


class Model(nn.Module):
    def __init__(self, input_dim=384, hidden=512, n_classes=4, dropout=0.2, n_res=2):
        super().__init__()
        layers = [nn.Linear(input_dim, hidden), nn.LayerNorm(hidden), nn.GELU(), nn.Dropout(dropout)]
        for _ in range(n_res):
            layers.append(ResBlock(hidden, dropout))
        self.trunk = nn.Sequential(*layers)
        self.head = nn.Sequential(nn.Linear(hidden, hidden // 2), nn.GELU(),
                                  nn.Dropout(dropout), nn.Linear(hidden // 2, n_classes))

    def forward(self, x):
        return self.head(self.trunk(x))


def load_data(path):
    import base64
    data = json.load(open(path))
    X = np.zeros((len(data), 384), dtype=np.float32)
    labels, dates = [], []
    for i, d in enumerate(data):
        v = np.frombuffer(base64.b64decode(d["vector_b64"]), dtype=np.float16).astype(np.float32)
        X[i] = v / (np.linalg.norm(v) or 1)
        labels.append(d["label"])
        dates.append(d.get("cve", ""))
    cls_to_idx = {c: i for i, c in enumerate(CLASSES)}
    y = np.array([cls_to_idx.get(l, -1) for l in labels])
    mask = y >= 0
    return X[mask], y[mask], [d for i, d in enumerate(dates) if mask[i]]


def train_one(config, X_train, y_train, X_val, y_val, device, epochs=200):
    torch.manual_seed(config["seed"])
    np.random.seed(config["seed"])

    model = Model(hidden=config["hidden"], dropout=config["dropout"],
                  n_res=config["n_res"]).to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=config["lr"], weight_decay=config["wd"])
    scheduler = torch.optim.lr_scheduler.OneCycleLR(
        optimizer, max_lr=config["lr"] * 3, total_steps=epochs * (len(X_train) // 256 + 1))

    # Class weights
    class_counts = np.bincount(y_train.cpu().numpy(), minlength=len(CLASSES))
    weights = len(y_train) / (len(CLASSES) * class_counts + 1)
    alpha = torch.tensor(weights, dtype=torch.float32, device=device)
    criterion = FocalLoss(alpha=alpha, gamma=config["focal_gamma"], label_smoothing=config["ls"])

    best_f1 = 0
    best_state = None
    patience_counter = 0

    from sklearn.metrics import f1_score

    for epoch in range(epochs):
        model.train()
        perm = torch.randperm(len(X_train), device=device)
        for bs in range(0, len(perm), 256):
            idx = perm[bs:bs + 256]
            xb, yb = X_train[idx], y_train[idx]
            # mixup
            lam = np.random.beta(0.2, 0.2)
            idx_shuf = torch.randperm(len(xb), device=device)
            xb = lam * xb + (1 - lam) * xb[idx_shuf]
            optimizer.zero_grad()
            out = model(xb)
            loss = lam * criterion(out, yb) + (1 - lam) * criterion(out, yb[idx_shuf])
            loss.backward()
            optimizer.step()
            scheduler.step()

        model.eval()
        with torch.no_grad():
            val_out = model(X_val)
            val_pred = val_out.argmax(dim=1).cpu().numpy()
            f1 = f1_score(y_val.cpu().numpy(), val_pred, average="macro")
            if f1 > best_f1:
                best_f1 = f1
                best_state = {k: v.cpu().clone() for k, v in model.state_dict().items()}
                patience_counter = 0
            else:
                patience_counter += 1
            if patience_counter >= 30:  # early stopping
                break

    # Load best
    if best_state:
        model.load_state_dict(best_state)
    model.eval()
    with torch.no_grad():
        val_pred = model(X_val).argmax(dim=1).cpu().numpy()

    from sklearn.metrics import accuracy_score, classification_report
    f1_macro = f1_score(y_val.cpu().numpy(), val_pred, average="macro")
    acc = accuracy_score(y_val.cpu().numpy(), val_pred)
    f1_per = f1_score(y_val.cpu().numpy(), val_pred, average=None)

    return {
        "config": config,
        "macro_f1": round(f1_macro, 4),
        "accuracy": round(acc, 4),
        "worst_class_f1": round(min(f1_per), 4),
        "f1_per_class": [round(f, 4) for f in f1_per],
        "best_state": best_state,
        "model": model,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(ROOT / "data/ml/ml_train_data.json"))
    ap.add_argument("--device", default="mps")
    args = ap.parse_args()

    device = torch.device(args.device if torch.backends.mps.is_available() else "cpu")
    print(f"Device: {device}")

    X, y, dates = load_data(args.data)
    print(f"Данные: {len(X)} items, {len(CLASSES)} классов")

    # Temporal split
    sorted_idx = np.argsort(dates)
    split = int(len(sorted_idx) * 0.8)
    train_idx, val_idx = sorted_idx[:split], sorted_idx[split:]
    print(f"Train: {len(train_idx)} | Val: {len(val_idx)}")

    X_train = torch.tensor(X[train_idx], device=device)
    y_train = torch.tensor(y[train_idx], device=device)
    X_val = torch.tensor(X[val_idx], device=device)
    y_val = torch.tensor(y[val_idx], device=device)

    # Hyperparameter sweep
    configs = [
        # baseline v2
        {"hidden": 256, "dropout": 0.2, "n_res": 2, "lr": 5e-4, "wd": 1e-4,
         "focal_gamma": 2.0, "ls": 0.1, "seed": 7, "epochs": 200},
        # larger + more regularization
        {"hidden": 512, "dropout": 0.3, "n_res": 3, "lr": 3e-4, "wd": 1e-3,
         "focal_gamma": 2.0, "ls": 0.15, "seed": 7, "epochs": 300},
        # smaller + less dropout
        {"hidden": 128, "dropout": 0.15, "n_res": 2, "lr": 1e-3, "wd": 1e-4,
         "focal_gamma": 2.5, "ls": 0.05, "seed": 7, "epochs": 300},
        # deep + residual heavy
        {"hidden": 384, "dropout": 0.25, "n_res": 4, "lr": 5e-4, "wd": 5e-4,
         "focal_gamma": 2.0, "ls": 0.1, "seed": 42, "epochs": 300},
        # wide + strong dropout
        {"hidden": 768, "dropout": 0.4, "n_res": 2, "lr": 3e-4, "wd": 1e-3,
         "focal_gamma": 2.0, "ls": 0.1, "seed": 42, "epochs": 300},
    ]

    results = []
    for i, cfg in enumerate(configs):
        print(f"\n=== Конфигурация {i+1}/{len(configs)}: hidden={cfg['hidden']} "
              f"res={cfg['n_res']} lr={cfg['lr']} dropout={cfg['dropout']} ===")
        result = train_one(cfg, X_train, y_train, X_val, y_val, device,
                           epochs=cfg["epochs"])
        print(f"  macro-F1: {result['macro_f1']} | acc: {result['accuracy']} | "
              f"worst: {result['worst_class_f1']} | per-class: {result['f1_per_class']}")
        results.append(result)

    # Сортируем по macro-F1
    results.sort(key=lambda r: -r["macro_f1"])
    best = results[0]

    print(f"\n{'=' * 60}")
    print(f"=== ИТОГИ SWEEP ===")
    print(f"{'=' * 60}")
    for i, r in enumerate(results):
        print(f"  #{i+1}: F1={r['macro_f1']} acc={r['accuracy']} "
              f"worst={r['worst_class_f1']} hidden={r['config']['hidden']} "
              f"res={r['config']['n_res']} lr={r['config']['lr']}")
    print(f"\nЛУЧШАЯ: #{1} macro-F1={best['macro_f1']}")

    # Сохраняем лучшую
    if best["macro_f1"] > 0.65:
        out = ROOT / "models" / "mlp_best_sweep.pth"
        torch.save({"state_dict": best["best_state"], "classes": CLASSES,
                    "config": best["config"],
                    "metrics": {"macro_f1": best["macro_f1"],
                                "accuracy": best["accuracy"]}}, str(out))
        print(f"Сохранено: {out}")
    else:
        print("Ни одна конфигурация не прошла порог 0.65 — нужна больше данных")


if __name__ == "__main__":
    main()
