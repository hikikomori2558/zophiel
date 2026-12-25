#!/usr/bin/env python3
"""Финальное обучение MLP v5 (hidden=1536, ~6.5M params) на Mac (MPS).
Данные: полный NVD embedded дамп (364K, с debian) + экспертные отчёты.
Классы определяются динамически из данных (pending отфильтровывается).
Рецепт идентичен peak_sweep (для сопоставимости результатов свипа)."""
import json
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from sklearn.metrics import f1_score, accuracy_score, classification_report

ROOT = Path(__file__).resolve().parent.parent
DUMP = ROOT / "data/ml/nvd_desc_embedded_full.jsonl"
EXPERT = ROOT / "data/ml/expert_embedded.jsonl"
OUT = ROOT / "models/mlp_v4_final.pth"
REGISTRY = ROOT / "models/registry.json"

HIDDEN = 1536
EPOCHS = 200
BATCH = 512
# Только классы, поддержанные объёмом данных (план, фаза -1: N>=1000).
# Классы-карлики из экспертных отчётов (3-49 примеров) не обучаем — это шум.
MIN_CLASS_N = 1000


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
        self.head = nn.Linear(hidden // 2, n_classes)

    def forward(self, x):
        x = self.input_proj(x)
        x = self.res1(x)
        x = self.res2(x)
        x = self.mid(x)
        return self.head(x)


def load_jsonl(path):
    X, labels = [], []
    n = 0
    with open(path) as f:
        for line in f:
            n += 1
            try:
                d = json.loads(line)
            except Exception:
                continue
            v = d.get("vector")
            if not isinstance(v, list) or len(v) != 384:
                continue
            X.append(v)
            labels.append(d.get("collapsed_class", ""))
    print(f"  {path.name}: {n} строк, {len(X)} валидных", flush=True)
    return np.array(X, dtype=np.float32), labels


def main():
    torch.manual_seed(42)
    np.random.seed(42)
    device = torch.device("mps" if torch.backends.mps.is_available() else "cpu")
    print(f"Device: {device}", flush=True)

    print("Загрузка данных...", flush=True)
    X_nvd, y_nvd_raw = load_jsonl(DUMP)
    X_exp, y_exp_raw = load_jsonl(EXPERT)

    X_all = np.concatenate([X_nvd, X_exp])
    y_all = y_nvd_raw + y_exp_raw

    # Динамические классы: всё, что реально присутствует в NVD-доминанте,
    # кроме pending. Классы меньше MIN_CLASS_N отбрасываются (несоразмерны).
    present = Counter(c for c in y_all if c and c != "pending")
    CLASSES = sorted(c for c, n in present.items() if n >= MIN_CLASS_N)
    dropped = {c: n for c, n in present.items() if n < MIN_CLASS_N}
    print(f"Классы ({len(CLASSES)}): {CLASSES}", flush=True)
    for c in CLASSES:
        print(f"  {c:<25} {present[c]}", flush=True)
    if dropped:
        print(f"Отброшены (N<{MIN_CLASS_N}): {dropped}", flush=True)

    cls_to_idx = {c: i for i, c in enumerate(CLASSES)}
    y_idx = np.array([cls_to_idx.get(c, -1) for c in y_all])
    # нормализация L2 (как в свипе)
    norms = np.linalg.norm(X_all, axis=1, keepdims=True)
    norms[norms == 0] = 1
    X = X_all / norms
    mask = y_idx >= 0
    X, y_idx = X[mask], y_idx[mask]
    print(f"ИТОГО: {len(X)} примеров, {len(CLASSES)} классов", flush=True)

    perm = np.random.permutation(len(X))
    split = int(len(X) * 0.8)
    train_idx, val_idx = perm[:split], perm[split:]
    print(f"Train: {len(train_idx)} | Val: {len(val_idx)}", flush=True)

    X_t = torch.tensor(X[train_idx], device=device)
    y_t = torch.tensor(y_idx[train_idx], device=device)
    X_v = torch.tensor(X[val_idx], device=device)
    y_v_np = y_idx[val_idx]

    # Focal loss + веса классов
    class_counts = np.bincount(y_idx[train_idx], minlength=len(CLASSES))
    class_weights = len(train_idx) / (len(CLASSES) * class_counts + 1)
    alpha = torch.tensor(class_weights, dtype=torch.float32, device=device)
    criterion = FocalLoss(alpha=alpha, gamma=2.0, label_smoothing=0.1)

    model = BigMLP(input_dim=384, hidden=HIDDEN, n_classes=len(CLASSES),
                   dropout=0.2).to(device)
    n_params = sum(p.numel() for p in model.parameters())
    print(f"Модель: {n_params} параметров ({n_params/1e6:.2f}M)", flush=True)

    optimizer = torch.optim.AdamW(model.parameters(), lr=1e-3, weight_decay=1e-4)
    steps_per_epoch = len(train_idx) // BATCH + 1
    scheduler = torch.optim.lr_scheduler.OneCycleLR(
        optimizer, max_lr=5e-3, total_steps=EPOCHS * steps_per_epoch)

    best_f1 = 0.0
    best_state = None
    t0 = time.time()
    for epoch in range(EPOCHS):
        model.train()
        order = torch.randperm(len(X_t), device=device)
        for bs in range(0, len(order), BATCH):
            idx = order[bs:bs + BATCH]
            xb, yb = X_t[idx], y_t[idx]
            lam = float(np.random.beta(0.2, 0.2))
            shuf = torch.randperm(len(xb), device=device)
            xb = lam * xb + (1 - lam) * xb[shuf]
            optimizer.zero_grad()
            out = model(xb)
            loss = lam * criterion(out, yb) + (1 - lam) * criterion(out, yb[shuf])
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            optimizer.step()
            scheduler.step()

        if (epoch + 1) % 5 == 0 or epoch == 0:
            model.eval()
            with torch.no_grad():
                val_pred = model(X_v).argmax(dim=1).cpu().numpy()
            f1 = f1_score(y_v_np, val_pred, average="macro")
            acc = accuracy_score(y_v_np, val_pred)
            el = time.time() - t0
            print(f"  ep {epoch+1}/{EPOCHS} F1={f1:.4f} acc={acc:.4f} "
                  f"[{el/60:.1f}м]", flush=True)
            if f1 > best_f1:
                best_f1 = f1
                best_state = {k: v.cpu().clone() for k, v in model.state_dict().items()}
                torch.save({"state_dict": best_state, "classes": CLASSES,
                            "params": n_params,
                            "metrics": {"macro_f1": best_f1, "epoch": epoch + 1}},
                           OUT)

    if best_state:
        model.load_state_dict(best_state)
    model.eval()
    with torch.no_grad():
        val_pred = model(X_v).argmax(dim=1).cpu().numpy()

    f1_macro = f1_score(y_v_np, val_pred, average="macro")
    acc = accuracy_score(y_v_np, val_pred)
    f1_per = f1_score(y_v_np, val_pred, average=None)
    print("\n=== ФИНАЛ ===", flush=True)
    print(f"macro-F1: {f1_macro:.4f}  accuracy: {acc:.4f}", flush=True)
    print(classification_report(y_v_np, val_pred, zero_division=0), flush=True)

    g1_1 = f1_macro >= 0.75
    g1_2 = min(f1_per) >= 0.40
    print("=== ВОРОТА G1 ===", flush=True)
    print(f"  G1-1 macro-F1 >= 0.75: {f1_macro:.4f} {'PASS' if g1_1 else 'FAIL'}", flush=True)
    print(f"  G1-2 worst-class >= 0.40: {min(f1_per):.4f} {'PASS' if g1_2 else 'FAIL'}", flush=True)
    verdict = g1_1 and g1_2
    print(f"ВЕРДИКТ: {'ПРИНЯТО' if verdict else 'ОТКЛОНЕНО'}", flush=True)

    try:
        reg = json.load(open(REGISTRY))
        reg["models"].append({
            "version": 5,
            "type": "mlp_v5_final",
            "path": str(OUT),
            "params": n_params,
            "val_f1": round(f1_macro, 4),
            "accuracy": round(acc, 4),
            "f1_per_class": [round(float(f), 4) for f in f1_per],
            "classes": CLASSES,
            "data_size": len(X),
            "device": str(device),
            "trained_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "status": "accepted" if verdict else "rejected",
        })
        json.dump(reg, open(REGISTRY, "w"), indent=1)
        print("Registry обновлён", flush=True)
    except Exception as e:
        print(f"registry err: {e}")

    with open(ROOT / "data/ml/mlp_v5_final.log", "a") as f:
        f.write(f"{time.strftime('%FT%TZ')} ФИНАЛ: F1={f1_macro:.4f} acc={acc:.4f} "
                f"params={n_params} data={len(X)} ПРИНЯТО={verdict}\n")


if __name__ == "__main__":
    main()
