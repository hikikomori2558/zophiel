#!/usr/bin/env python3
"""Модель 1 v7: фид-домен через CVE-linked дистанционную разметку.

Провал v6 показал: weak-regex на фидах дегенеративен (85/109 -> trust).
Правильный перенос: фид-айтемы с упомянутым CVE получают класс этого CVE
из cwe_labels (тот же COLLAPSE-конструкт, что и в золотой разметке).
8 141 таких айтемов. Схемы: (a) mlp_v5 + FT, (b) scratch. Вал: 200 gold.
"""
import json
import re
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

DB = "file:/opt/zophiel/data/zophiel.db?mode=ro"
GOLD = "/tmp/sample200.json"
GOLD_LABELS = "/tmp/labels200.json"
V5 = "/opt/zophiel/models/mlp_v4_final.pth"
CLASSES = ["infrastructure", "technical_boundary", "trust_boundary"]
CLSMAP = {"trust_boundary": "trust_boundary",
          "parsing_differential": "technical_boundary",
          "protocol_confusion": "technical_boundary",
          "hardware_firmware": "infrastructure",
          "supply_chain": "infrastructure",
          "identity_auth": "infrastructure"}
SHORT = {"INF": "infrastructure", "TB": "technical_boundary", "TR": "trust_boundary"}
CVE_RE = re.compile(r"CVE-\d{4}-\d{4,7}", re.I)
EPOCHS = 25
BATCH = 128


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

    cve2cls = {r["cve"]: CLSMAP.get(r["taxonomy_class"])
               for r in conn.execute("SELECT cve, taxonomy_class FROM cwe_labels")}
    gold_rows = json.load(open(GOLD))
    gold_labels = json.load(open(GOLD_LABELS))
    gold_ids = {r["id"] for r in gold_rows}

    rows = conn.execute(
        """SELECT id, title, substr(body,1,800) b FROM items
           WHERE vector IS NOT NULL AND is_duplicate=0 AND passed_prefilter=1"""
    ).fetchall()
    ids, ys = [], []
    for r in rows:
        if r["id"] in gold_ids:
            continue
        cls = None
        for c in CVE_RE.findall((r["title"] or "") + " " + (r["b"] or "")):
            cls = cve2cls.get(c.upper())
            if cls:
                break
        if cls:
            ids.append(r["id"])
            ys.append(CLASSES.index(cls))
    print(f"CVE-linked фид-трейн: {len(ys)}", Counter(ys), flush=True)

    perm = np.random.permutation(len(ys))
    tr, va = perm[: int(len(ys) * 0.9)], perm[int(len(ys) * 0.9):]
    X = load_vecs(conn, ids)
    Xtr = torch.tensor(X[tr], device=dev)
    ytr = torch.tensor(np.array(ys)[tr], device=dev)
    Xva = torch.tensor(X[va], device=dev)
    yva = np.array(ys)[va]

    gm = [i for i in range(len(gold_rows)) if gold_labels[str(i + 1)] != "UNK"]
    gX = torch.tensor(load_vecs(conn, [gold_rows[i]["id"] for i in gm]), device=dev)
    gy = np.array([CLASSES.index(SHORT[gold_labels[str(i + 1)]]) for i in gm])
    gAll = torch.tensor(load_vecs(conn, [r["id"] for r in gold_rows]), device=dev)
    gUnk = np.array([gold_labels[str(i + 1)] == "UNK" for i in range(len(gold_rows))])

    from sklearn.metrics import f1_score

    def ev(model, tag):
        model.eval()
        with torch.no_grad():
            pv = model(Xva).argmax(1).cpu().numpy()
            pg = model(gX).argmax(1).cpu().numpy()
            pa = model(gAll).argmax(1).cpu().numpy()
            ca = torch.softmax(model(gAll), 1).max(1).values.numpy()
        f1 = f1_score(gy, pg, average="macro")
        pu = ca < 0.5
        tp = int((pu & gUnk).sum())
        fp = int((pu & ~gUnk).sum())
        fn = int((~pu & gUnk).sum())
        print(f"  [{tag}] dist-val F1={f1_score(yva, pv, average='macro'):.3f} | "
              f"GOLD F1={f1:.3f} per={np.round(f1_score(gy, pg, average=None),2).tolist()} "
              f"| UNK: P={tp/max(tp+fp,1):.2f} R={tp/max(tp+fn,1):.2f} "
              f"n={int(pu.sum())} [{time.time()-t0:.0f}с]", flush=True)
        return f1

    crit = nn.CrossEntropyLoss()
    out = {}

    ck = torch.load(V5, map_location="cpu", weights_only=False)
    ft = BigMLP(384, 1536, 3, dropout=0.2)
    ft.load_state_dict(ck["state_dict"])
    ft.to(dev)
    opt = torch.optim.AdamW(ft.parameters(), lr=1e-4, weight_decay=1e-4)
    sch = torch.optim.lr_scheduler.CosineAnnealingLR(opt, EPOCHS)
    best = (0, None)
    for ep in range(EPOCHS):
        ft.train()
        o = torch.randperm(len(Xtr))
        for b in range(0, len(o), BATCH):
            i = o[b:b + BATCH]
            opt.zero_grad()
            crit(ft(Xtr[i]), ytr[i]).backward()
            opt.step()
        sch.step()
        f1 = ev(ft, f"FT ep{ep+1}")
        if f1 > best[0]:
            best = (f1, {k: v.clone() for k, v in ft.state_dict().items()})
    out["ft_v5"] = best

    sc = BigMLP(384, 512, 3, dropout=0.3).to(dev)
    opt2 = torch.optim.AdamW(sc.parameters(), lr=1e-3, weight_decay=1e-4)
    sch2 = torch.optim.lr_scheduler.OneCycleLR(
        opt2, max_lr=3e-3, total_steps=EPOCHS * (len(Xtr) // BATCH + 1))
    best2 = (0, None)
    for ep in range(EPOCHS):
        sc.train()
        o = torch.randperm(len(Xtr))
        for b in range(0, len(o), BATCH):
            i = o[b:b + BATCH]
            opt2.zero_grad()
            crit(sc(Xtr[i]), ytr[i]).backward()
            opt2.step()
            sch2.step()
        f1 = ev(sc, f"SCR ep{ep+1}")
        if f1 > best2[0]:
            best2 = (f1, {k: v.clone() for k, v in sc.state_dict().items()})
    out["scratch"] = best2

    winner = max(out, key=lambda k: out[k][0])
    print(f"\nПОБЕДИТЕЛЬ: {winner} gold macro-F1={out[winner][0]:.3f}")
    torch.save({"state_dict": out[winner][1], "classes": CLASSES,
                "scope": "feed", "recipe": f"{winner}+cve_linked_dist",
                "gold_f1": round(out[winner][0], 4), "gold_n": len(gy),
                "dist_train": int(len(tr))},
               "/opt/zophiel/models/mlp_v7_feed.pth")
    print("сохранено: models/mlp_v7_feed.pth")


if __name__ == "__main__":
    main()
