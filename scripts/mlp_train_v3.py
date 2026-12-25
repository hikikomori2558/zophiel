#!/usr/bin/env python3
"""MLP-классификатор v3: обучается на NVD описаниях + нашем корпусе.
До 5M параметров, focal loss, cosine schedule, label smoothing, mixup.

Usage: python scripts/mlp_train_v3.py [--hidden 512] [--epochs 200] [--lr 1e-3]
"""
import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]

import torch
import torch.nn as nn
import torch.nn.functional as F

CLASSES = ["ai_agent_trust", "infrastructure", "technical_boundary", "trust_boundary"]
CLS_TO_IDX = {c: i for i, c in enumerate(CLASSES)}


class FocalLoss(nn.Module):
    def __init__(self, alpha=None, gamma=2.0, label_smoothing=0.1):
        super().__init__()
        self.gamma = gamma
        self.alpha = alpha
        self.label_smoothing = label_smoothing

    def forward(self, inputs, targets):
        n_classes = inputs.size(1)
        # label smoothing
        one_hot = F.one_hot(targets, n_classes).float()
        smooth = one_hot * (1 - self.label_smoothing) + self.label_smoothing / n_classes
        log_pt = F.log_softmax(inputs, dim=1)
        ce = -(smooth * log_pt).sum(dim=1)
        pt = torch.exp(-ce)
        if self.alpha is not None:
            at = self.alpha[targets]
            ce = at * ce
        return ((1 - pt) ** self.gamma * ce).mean()


class ResidualBlock(nn.Module):
    def __init__(self, dim, dropout):
        super().__init__()
        self.fc = nn.Linear(dim, dim)
        self.norm = nn.LayerNorm(dim)
        self.drop = nn.Dropout(dropout)

    def forward(self, x):
        return self.norm(x + self.drop(F.relu(self.fc(x))))


class MLPv3(nn.Module):
    def __init__(self, input_dim=384, hidden=512, n_classes=4, dropout=0.2):
        super().__init__()
        self.input_proj = nn.Sequential(
            nn.Linear(input_dim, hidden),
            nn.LayerNorm(hidden),
            nn.GELU(),
            nn.Dropout(dropout),
        )
        self.res1 = ResidualBlock(hidden, dropout)
        self.res2 = ResidualBlock(hidden, dropout)
        self.head = nn.Sequential(
            nn.Linear(hidden, hidden // 2),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(hidden // 2, n_classes),
        )

    def forward(self, x):
        x = self.input_proj(x)
        x = self.res1(x)
        x = self.res2(x)
        return self.head(x)


def mixup_data(x, y, alpha=0.2):
    lam = np.random.beta(alpha, alpha)
    batch_size = x.size(0)
    index = torch.randperm(batch_size, device=x.device)
    mixed_x = lam * x + (1 - lam) * x[index]
    y_a, y_b = y, y[index]
    return mixed_x, y_a, y_b, lam


def load_training_data(embedded_path):
    """Загружает NVD встроенные + наш корпус."""
    X, y, dates = [], [], []
    for line in open(embedded_path):
        d = json.loads(line)
        X.append(d["vector"])
        y.append(d["collapsed_class"])
        dates.append(d.get("cve", ""))  # CVE ID как proxy для времени

    X = np.array(X, dtype=np.float32)
    # нормализация
    norms = np.linalg.norm(X, axis=1, keepdims=True)
    norms[norms == 0] = 1
    X = X / norms

    cls_to_idx = {c: i for i, c in enumerate(CLASSES)}
    y_idx = np.array([cls_to_idx.get(l, -1) for l in y])
    mask = y_idx >= 0
    return X[mask], y_idx[mask], mask


def load_corpus_vectors(corpus_path):
    """Загружает наш корпус items с векторами и CWE-метками."""
    data = json.load(open(corpus_path))
    X, y, dates = [], [], []
    import base64
    for d in data:
        v = np.frombuffer(base64.b64decode(d["vector_b64"]), dtype=np.float16).astype(np.float32)
        X.append(v / (np.linalg.norm(v) or 1))
        y.append(d["label"])
        dates.append(d.get("cve", ""))
    X = np.array(X, dtype=np.float32)
    cls_to_idx = {c: i for i, c in enumerate(CLASSES)}
    y_idx = np.array([cls_to_idx.get(l, -1) for l in y])
    mask = y_idx >= 0
    return X[mask], y_idx[mask], mask


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--embedded", default="/opt/zophiel/data/nvd_desc_embedded.jsonl")
    ap.add_argument("--corpus", default=str(ROOT / "data/ml/ml_train_data.json"))
    ap.add_argument("--epochs", type=int, default=200)
    ap.add_argument("--lr", type=float, default=1e-3)
    ap.add_argument("--hidden", type=int, default=512)
    ap.add_argument("--batch", type=int, default=256)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--device", default="mps")
    args = ap.parse_args()

    torch.manual_seed(args.seed)
    np.random.seed(args.seed)
    device = torch.device(args.device if torch.backends.mps.is_available() else "cpu")
    print(f"Device: {device}")

    # Данные: NVD embedded (основной) + corpus (дополнительный)
    X_nvd, y_nvd, _ = load_training_data(args.embedded)
    print(f"NVD embedded: {len(X_nvd)}")

    try:
        X_corpus, y_corpus, _ = load_corpus_vectors(args.corpus)
        print(f"Corpus vectors: {len(X_corpus)}")
        X = np.concatenate([X_nvd, X_corpus])
        y = np.concatenate([y_nvd, y_corpus])
    except Exception as e:
        print(f"Corpus load failed ({e}), using NVD only")
        X, y = X_nvd, y_nvd

    print(f"Total training: {len(X)} items, {len(CLASSES)} классов")
    from collections import Counter
    for cls, n in Counter([CLASSES[i] for i in y]).most_common():
        print(f"  {cls:<25} {n}")

    # Temporal split (по CVE ID как proxy — NVD отсортирован по ID)
    # Простое разделение: 80/20 random с seed
    np.random.seed(args.seed)
    perm = np.random.permutation(len(X))
    split = int(len(X) * 0.8)
    train_idx, val_idx = perm[:split], perm[split:]
    print(f"Train: {len(train_idx)} | Val: {len(val_idx)}")

    X_t = torch.tensor(X[train_idx], device=device)
    y_t = torch.tensor(y[train_idx], device=device)
    X_v = torch.tensor(X[val_idx], device=device)
    y_v = torch.tensor(y[val_idx], device=device)

    # Focal loss + class weights
    class_counts = np.bincount(y[train_idx], minlength=len(CLASSES))
    class_weights = len(train_idx) / (len(CLASSES) * class_counts + 1)
    alpha = torch.tensor(class_weights, dtype=torch.float32, device=device)
    criterion = FocalLoss(alpha=alpha, gamma=2.0, label_smoothing=0.1)

    # Модель
    model = MLPv3(input_dim=384, hidden=args.hidden, n_classes=len(CLASSES),
                  dropout=0.2).to(device)
    param_count = sum(p.numel() for p in model.parameters())
    print(f"Модель: {param_count} параметров")

    optimizer = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=1e-4)
    scheduler = torch.optim.lr_scheduler.OneCycleLR(
        optimizer, max_lr=args.lr * 5, total_steps=args.epochs * (len(train_idx) // args.batch + 1))

    # Обучение
    best_f1 = 0
    best_state = None
    from sklearn.metrics import f1_score, accuracy_score, classification_report

    for epoch in range(args.epochs):
        model.train()
        # Мини-батчи с mixup
        perm = torch.randperm(len(X_t), device=device)
        total_loss = 0
        n_batches = 0
        for batch_start in range(0, len(perm), args.batch):
            batch_idx = perm[batch_start:batch_start + args.batch]
            xb, yb = X_t[batch_idx], y_t[batch_idx]
            xb, y_a, y_b, lam = mixup_data(xb, yb)
            optimizer.zero_grad()
            out = model(xb)
            loss = lam * criterion(out, y_a) + (1 - lam) * criterion(out, y_b)
            loss.backward()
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
                f1_macro = f1_score(val_true, val_pred, average="macro")
                acc = accuracy_score(val_true, val_pred)
                f1_per = f1_score(val_true, val_pred, average=None)
                print(f"  ep {epoch+1}/{args.epochs} loss={total_loss/n_batches:.4f} "
                      f"val-F1={f1_macro:.4f} acc={acc:.4f} "
                      f"per-class={[round(f, 3) for f in f1_per]}")
                if f1_macro > best_f1:
                    best_f1 = f1_macro
                    best_state = {k: v.cpu().clone() for k, v in model.state_dict().items()}

    # Финал с best weights
    if best_state:
        model.load_state_dict(best_state)
    model.eval()
    with torch.no_grad():
        val_out = model(X_v)
        val_pred = val_out.argmax(dim=1).cpu().numpy()

    f1_macro = f1_score(y_v.cpu().numpy(), val_pred, average="macro")
    acc = accuracy_score(y_v.cpu().numpy(), val_pred)
    print(f"\n=== ФИНАЛ (best) ===")
    print(f"macro-F1: {f1_macro:.4f}")
    print(f"accuracy: {acc:.4f}")
    print(classification_report(y_v.cpu().numpy(), val_pred,
                                target_names=CLASSES, zero_division=0))

    # Ворота
    f1_per = f1_score(y_v.cpu().numpy(), val_pred, average=None)
    g1_1 = f1_macro >= 0.75
    g1_2 = all(f >= 0.40 for f in f1_per)
    print(f"\n=== ВОРОТА ===")
    print(f"  G1-1 macro-F1 >= 0.75: {f1_macro:.4f} {'PASS' if g1_1 else 'FAIL'}")
    print(f"  G1-2 worst-class >= 0.40: {min(f1_per):.4f} {'PASS' if g1_2 else 'FAIL'}")
    all_pass = g1_1 and g1_2
    print(f"ВЕРДИКТ: {'ПРИНЯТО' if all_pass else 'ОТКЛОНЕНО'}")

    # Сохранение
    if all_pass:
        out = ROOT / "models" / "mlp_v3_best.pth"
        torch.save({"state_dict": best_state, "classes": CLASSES,
                    "metrics": {"macro_f1": f1_macro, "accuracy": acc}},
                   str(out))
        print(f"Сохранено: {out}")

    return 0 if all_pass else 1


if __name__ == "__main__":
    sys.exit(main())
