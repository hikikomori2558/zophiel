#!/usr/bin/env python3
"""Модель 1 v6: доменная адаптация классификатора под фид-домен.

Диагноз 08.10: mlp_v5 (NVD-обучение) на фидах macro-F1 0.408. Лекарство:
файнтюн на слабой разметке фид-корпуса (weak_label, single-class) в тех же
3 классах COLLAPSE. Валидация — 200 вручную размеченных (gold, вне трейна).
Сравниваются: (a) mlp_v5 + файнтюн, (b) MLP с нуля на фид-слабых метках.
Победитель деплоится со scope=feed.
"""
import json
import sqlite3
import sys
import time
from collections import Counter

import numpy as np
import torch
import torch.nn as nn

sys.path.insert(0, "/opt/zophiel")
sys.path.insert(0, "/opt/zophiel/scripts")
from mlp_v4_final_mac import BigMLP
from zophiel.weak_labels import weak_label

DB = "file:/opt/zophiel/data/zophiel.db?mode=ro"
GOLD = "/tmp/sample200.json"
GOLD_LABELS = "/tmp/labels200.json"
V5 = "/opt/zophiel/models/mlp_v4_final.pth"
CLASSES = ["infrastructure", "technical_boundary", "trust_boundary"]
COLLAPSE = {
    "trust_boundary": "trust_boundary",
    "parsing_differential": "technical_boundary",
    "protocol_confusion": "technical_boundary",
    "hardware_firmware": "infrastructure",
    "supply_chain": "infrastructure",
    "identity_auth": "infrastructure",
    # ai_agent_trust в gold размечен UNK — из обучения исключён
}
SHORT = {"INF": "infrastructure", "TB": "technical_boundary", "TR": "trust_boundary"}
EPOCHS_FT = 12
EPOCHS_SCRATCH = 40
BATCH = 256


def load_vecs(conn, ids):
    X = np.zeros((len(ids), 384), dtype=np.float32)
    for i, iid in enumerate(ids):
        row = conn.execute("SELECT vector FROM items WHERE id=?", (iid,)).fetchone()
        v = np.frombuffer(row[0], dtype=np.float16).astype(np.float32)
        n = np.linalg.norm(v)
        X[i] = v / n if n else v
    return X


def main():
    t0 = time.time()
    torch.manual_seed(42)
    np.random.seed(42)
    dev = torch.device("cpu")
    conn = sqlite3.connect(DB, uri=True)
    conn.row_factory = sqlite3.Row

    gold_rows = json.load(open(GOLD))
    gold_labels = json.load(open(GOLD_LABELS))
    gold_ids = [r["id"] for r in gold_rows]

    rows = conn.execute(
        """SELECT id, title, substr(body,1,600) body FROM items
           WHERE vector IS NOT NULL AND is_duplicate=0 AND passed_prefilter=1"""
    ).fetchall()
    Xs, ys, ids = [], [], []
    for r in rows:
        lab = weak_label((r["title"] or "") + " " + (r["body"] or ""))
        cls = COLLAPSE.get(lab)
        if cls and r["id"] not in gold_ids:
            Xs.append(r["id"])
            ys.append(CLASSES.index(cls))
    print(f"фид-слабые (3 класса, без gold): {len(ys)}", Counter(ys), flush=True)

    # train/val split слабого набора (мониторинг переобучения)
    perm = np.random.permutation(len(ys))
    tr_i = perm[: int(len(ys) * 0.9)]
    va_i = perm[int(len(ys) * 0.9):]
    Xw = load_vecs(conn, Xs)
    Xw_t = torch.tensor(Xw[tr_i], device=dev)
    yw_t = torch.tensor(np.array(ys)[tr_i], device=dev)
    Xw_v = torch.tensor(Xw[va_i], device=dev)
    yw_v = np.array(ys)[va_i]

    gold_X = load_vecs(conn, gold_ids)
    gold_y = []
    for i in range(len(gold_rows)):
        lab = gold_labels[str(i + 1)]
        if lab != "UNK":
            gold_y.append(SHORT[lab])
    gold_mask = [i for i in range(len(gold_rows))
                 if gold_labels[str(i + 1)] != "UNK"]
    gold_Xc = torch.tensor(gold_X[gold_mask], device=dev)
    gold_yc = np.array([CLASSES.index(gold_y[j]) for j in range(len(gold_y))])
    gold_all = torch.tensor(gold_X, device=dev)

    from sklearn.metrics import f1_score

    def evaluate(model, tag):
        model.eval()
        with torch.no_grad():
            pred = model(gold_Xc).argmax(1).cpu().numpy()
            weak_va = model(Xw_v).argmax(1).cpu().numpy()
            all_p = model(gold_all).argmax(1).cpu().numpy()
            all_c = torch.softmax(model(gold_all), 1).max(1).values.numpy()
        f1 = f1_score(gold_yc, pred, average="macro")
        f1w = f1_score(yw_v, weak_va, average="macro")
        # UNK-режим: conf<0.5 -> UNK; точность UNK-детекции
        unk_gold = np.array([gold_labels[str(i + 1)] == "UNK"
                             for i in range(len(gold_rows))])
        pred_unk = all_c < 0.5
        tp = int((pred_unk & unk_gold).sum())
        fp = int((pred_unk & ~unk_gold).sum())
        fn = int((~pred_unk & unk_gold).sum())
        prec_unk = tp / max(tp + fp, 1)
        rec_unk = tp / max(tp + fn, 1)
        print(f"  [{tag}] weak-val F1={f1w:.3f} | GOLD macro-F1={f1:.3f} "
              f"per-class={np.round(f1_score(gold_yc, pred, average=None),2).tolist()} "
              f"| UNK-дет: P={prec_unk:.2f} R={rec_unk:.2f} "
              f"(пред-UNK={int(pred_unk.sum())}/200) [{time.time()-t0:.0f}с]", flush=True)
        return f1

    results = {}

    # (a) файнтюн mlp_v5
    ck = torch.load(V5, map_location="cpu", weights_only=False)
    ft = BigMLP(384, 1536, len(CLASSES), dropout=0.2)
    ft.load_state_dict(ck["state_dict"])
    ft.to(dev)
    counts = np.bincount(np.array(ys)[tr_i], minlength=3)
    w = len(tr_i) / (3 * counts + 1)
    crit = nn.CrossEntropyLoss(weight=torch.tensor(w, dtype=torch.float32))
    opt = torch.optim.AdamW(ft.parameters(), lr=5e-5, weight_decay=1e-4)
    best = (0, None)
    for ep in range(EPOCHS_FT):
        ft.train()
        order = torch.randperm(len(Xw_t))
        for b in range(0, len(order), BATCH):
            idx = order[b:b + BATCH]
            opt.zero_grad()
            loss = crit(ft(Xw_t[idx]), yw_t[idx])
            loss.backward()
            opt.step()
        f1 = evaluate(ft, f"FT ep{ep+1}")
        if f1 > best[0]:
            best = (f1, {k: v.clone() for k, v in ft.state_dict().items()})
    results["finetune_v5"] = best
    print(f"FT best gold F1={best[0]:.3f}", flush=True)

    # (b) с нуля
    sc = BigMLP(384, 512, len(CLASSES), dropout=0.3).to(dev)
    opt2 = torch.optim.AdamW(sc.parameters(), lr=1e-3, weight_decay=1e-4)
    sch = torch.optim.lr_scheduler.OneCycleLR(
        opt2, max_lr=3e-3, total_steps=EPOCHS_SCRATCH * (len(Xw_t) // BATCH + 1))
    best2 = (0, None)
    for ep in range(EPOCHS_SCRATCH):
        sc.train()
        order = torch.randperm(len(Xw_t))
        for b in range(0, len(order), BATCH):
            idx = order[b:b + BATCH]
            opt2.zero_grad()
            loss = crit(sc(Xw_t[idx]), yw_t[idx])
            loss.backward()
            opt2.step()
            sch.step()
        f1 = evaluate(sc, f"SCRATCH ep{ep+1}")
        if f1 > best2[0]:
            best2 = (f1, {k: v.clone() for k, v in sc.state_dict().items()})
    results["scratch"] = best2
    print(f"SCRATCH best gold F1={best2[0]:.3f}", flush=True)

    winner = max(results, key=lambda k: results[k][0])
    print(f"\nПОБЕДИТЕЛЬ: {winner} gold macro-F1={results[winner][0]:.3f}")
    torch.save({"state_dict": results[winner][1], "classes": CLASSES,
                "scope": "feed", "base": winner,
                "gold_f1": round(results[winner][0], 4),
                "gold_n": len(gold_y), "weak_train": int(len(tr_i))},
               "/opt/zophiel/models/mlp_v6_feed.pth")
    print("сохранено: models/mlp_v6_feed.pth")


if __name__ == "__main__":
    main()
