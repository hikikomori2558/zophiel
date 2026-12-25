#!/usr/bin/env python3
"""MLP-классификатор для Zophiel: 384d → 192 → 3 класса.
Mac M5 + MPS. Focal loss для дисбаланса. Ворота G1-1..G1-8.

Usage: python scripts/mlp_train.py [--epochs 100] [--lr 1e-3]
"""
import argparse
import base64
import json
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]

try:
    import torch
    import torch.nn as nn
    import torch.nn.functional as F
    HAS_TORCH = True
except ImportError:
    HAS_TORCH = False
    print("PyTorch не установлен — установи: pip install torch")


class FocalLoss(nn.Module):
    """Focal Loss для имбалансных классов (Lin et al., 2017)."""
    def __init__(self, alpha=None, gamma=2.0):
        super().__init__()
        self.gamma = gamma
        self.alpha = alpha  # tensor of per-class weights

    def forward(self, inputs, targets):
        ce = F.cross_entropy(inputs, targets, reduction="none")
        pt = torch.exp(-ce)
        if self.alpha is not None:
            at = self.alpha[targets]
            ce = at * ce
        return ((1 - pt) ** self.gamma * ce).mean()


class MLPClassifier(nn.Module):
    def __init__(self, input_dim=384, hidden=192, n_classes=3, dropout=0.3):
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(input_dim, hidden),
            nn.ReLU(),
            nn.Dropout(dropout),
            nn.Linear(hidden, n_classes),
        )

    def forward(self, x):
        return self.net(x)


def load_data(path):
    data = json.load(open(path))
    X = np.zeros((len(data), 384), dtype=np.float32)
    labels = []
    for i, d in enumerate(data):
        v = np.frombuffer(base64.b64decode(d["vector_b64"]), dtype=np.float16).astype(np.float32)
        X[i] = v / (np.linalg.norm(v) or 1)
        labels.append(d["label"])
    return X, labels, data


def temporal_split(dates, train_frac=0.8):
    """Temporal split: train по времени, val — последние 20%."""
    sorted_idx = np.argsort(dates)
    split = int(len(sorted_idx) * train_frac)
    train_idx = sorted_idx[:split]
    val_idx = sorted_idx[split:]
    return train_idx, val_idx


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(ROOT / "data/ml/ml_train_data.json"))
    ap.add_argument("--epochs", type=int, default=100)
    ap.add_argument("--lr", type=float, default=1e-3)
    ap.add_argument("--hidden", type=int, default=192)
    ap.add_argument("--dropout", type=float, default=0.3)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    if not HAS_TORCH:
        print("PyTorch не установлен")
        return 1

    torch.manual_seed(args.seed)
    np.random.seed(args.seed)
    device = torch.device("mps" if torch.backends.mps.is_available() else "cpu")
    print(f"Device: {device}")

    # Данные
    data = json.load(open(args.data))
    X, labels_raw, raw = load_data(args.data)
    dates = [d.get("published", "")[:10] for d in data]

    # Классы
    classes = sorted(set(labels_raw))
    cls_to_idx = {c: i for i, c in enumerate(classes)}
    y = np.array([cls_to_idx[l] for l in labels_raw])
    n_classes = len(classes)
    print(f"Классов: {n_classes} {classes}")
    from collections import Counter
    dist = Counter(labels_raw)
    for c, n in dist.most_common():
        print(f"  {c:<25} {n}")

    # Temporal split
    train_idx, val_idx = temporal_split(dates)
    print(f"Train: {len(train_idx)} | Val: {len(val_idx)}")

    X_train = torch.tensor(X[train_idx], device=device)
    y_train = torch.tensor(y[train_idx], device=device)
    X_val = torch.tensor(X[val_idx], device=device)
    y_val = torch.tensor(y[val_idx], device=device)

    # Focal loss с class weights (обратная частота)
    class_counts = np.bincount(y[train_idx], minlength=n_classes)
    class_weights = len(train_idx) / (n_classes * class_counts + 1)
    alpha = torch.tensor(class_weights, dtype=torch.float32, device=device)
    criterion = FocalLoss(alpha=alpha, gamma=2.0)

    # Модель
    model = MLPClassifier(input_dim=384, hidden=args.hidden, n_classes=n_classes,
                          dropout=args.dropout).to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=1e-4)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=args.epochs)

    # Class weights для focal
    param_count = sum(p.numel() for p in model.parameters())
    print(f"Модель: {param_count} параметров")

    # Обучение
    best_f1 = 0
    best_epoch = 0
    for epoch in range(args.epochs):
        model.train()
        optimizer.zero_grad()
        out = model(X_train)
        loss = criterion(out, y_train)
        loss.backward()
        optimizer.step()
        scheduler.step()

        if (epoch + 1) % 10 == 0 or epoch == 0:
            model.eval()
            with torch.no_grad():
                val_out = model(X_val)
                val_pred = val_out.argmax(dim=1).cpu().numpy()
                val_true = y_val.cpu().numpy()
                from sklearn.metrics import f1_score, accuracy_score
                f1_macro = f1_score(val_true, val_pred, average="macro")
                f1_per = f1_score(val_true, val_pred, average=None)
                acc = accuracy_score(val_true, val_pred)
                print(f"  ep {epoch+1}/{args.epochs} loss={loss.item():.4f} "
                      f"val-F1={f1_macro:.4f} val-acc={acc:.4f} "
                      f"per-class={[round(f,3) for f in f1_per]}")
                if f1_macro > best_f1:
                    best_f1 = f1_macro
                    best_epoch = epoch + 1

    # Финальная оценка
    model.eval()
    with torch.no_grad():
        val_out = model(X_val)
        val_pred = val_out.argmax(dim=1).cpu().numpy()
        val_conf = F.softmax(val_out, dim=1).max(dim=1).values.cpu().numpy()

    from sklearn.metrics import f1_score, accuracy_score, classification_report
    f1_macro = f1_score(y_val.cpu().numpy(), val_pred, average="macro")
    acc = accuracy_score(y_val.cpu().numpy(), val_pred)

    print(f"\n=== ФИНАЛ ===")
    print(f"macro-F1: {f1_macro:.4f}")
    print(f"accuracy: {acc:.4f}")
    print(f"best epoch: {best_epoch}")
    print(classification_report(y_val.cpu().numpy(), val_pred,
                                target_names=classes, zero_division=0))

    # Ворота
    print("=== ВОРОТА G1 ===")
    g1_1 = f1_macro >= 0.75
    f1_per = f1_score(y_val.cpu().numpy(), val_pred, average=None)
    g1_2 = all(f >= 0.40 for f in f1_per)
    g1_3 = acc >= 0.95
    print(f"  G1-1 macro-F1 >= 0.75: {f1_macro:.4f} {'✅' if g1_1 else '❌'}")
    print(f"  G1-2 worst-class >= 0.40: {min(f1_per):.4f} {'✅' if g1_2 else '❌'}")
    print(f"  G1-3 accuracy >= 0.95: {acc:.4f} {'✅' if g1_3 else '❌'}")

    all_pass = g1_1 and g1_2 and g1_3
    print(f"\nВЕРДИКТ: {'ПРИНЯТО' if all_pass else 'ОТКЛОНЕНО'}")

    # Сохранение
    if all_pass:
        out_path = ROOT / "models" / "mlp_classifier_v1.pth"
        torch.save(model.state_dict(), str(out_path))
        print(f"Модель сохранена: {out_path}")

        # Экспорт в ONNX
        try:
            dummy = torch.randn(1, 384, device=device)
            onnx_path = ROOT / "models" / "mlp_classifier_v1.onnx"
            torch.onnx.export(model, dummy, str(onnx_path), input_names=["input"],
                              output_names=["output"])
            print(f"ONNX: {onnx_path}")
        except Exception as e:
            print(f"ONNX export failed: {e}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
