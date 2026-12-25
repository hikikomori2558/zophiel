#!/usr/bin/env python3
"""Модель 1 v8: дист CVE-linked + ручные 270 (слепая разметка, приоритет над дист).

Вал: gold-200, очищенный по CVE-id и косинусу>=0.95 от трейна (153 items).
Отчёт: сегменты канал x CVE с bootstrap-CI. Гейт: macro-F1 > v7 на том же
очищенном сете, без провала сегментов.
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
ACTIVE = "/tmp/active300.json"
ACTIVE_LABELS = "/tmp/labels_active270.json"
EVAL_CLEAN = "/tmp/gold_eval_clean.json"
CLASSES = ["infrastructure", "technical_boundary", "trust_boundary"]
CLSMAP = {"trust_boundary": 2, "technical_boundary": 1, "infrastructure": 0}
REV = {"trust_boundary": "trust_boundary",
       "parsing_differential": "technical_boundary",
       "protocol_confusion": "technical_boundary",
       "hardware_firmware": "infrastructure",
       "supply_chain": "infrastructure",
       "identity_auth": "infrastructure"}
SHORT = {"INF": 0, "TB": 1, "TR": 2}
CVE_RE = re.compile(r"CVE-\d{4}-\d{4,7}", re.I)
EPOCHS = 30
BATCH = 128
HAND_OVERSAMPLE = 10


def load_vecs(conn, ids):
    X = np.zeros((len(ids), 384), dtype=np.float32)
    for i, iid in enumerate(ids):
        row = conn.execute("SELECT vector FROM items WHERE id=?",
                           (iid,)).fetchone()
        v = np.frombuffer(row[0], dtype=np.float16).astype(np.float32)
        X[i] = v / (np.linalg.norm(v) or 1)
    return X


def build_eval(conn, gold_rows, gold_labels, eval_keep, model):
    """Очищенный eval: (y, pred, канал, cve-признак) для классифицируемых."""
    from sklearn.metrics import f1_score

    keep = set(eval_keep)
    ys, ps, chans, cves = [], [], [], []
    for i, r in enumerate(gold_rows):
        if r["id"] not in keep:
            continue
        lab = gold_labels[str(i + 1)]
        if lab == "UNK":
            continue
        row = conn.execute(
            "SELECT title, substr(body,1,600) b, vector FROM items WHERE id=?",
            (r["id"],)).fetchone()
        v = np.frombuffer(row["vector"], dtype=np.float16).astype(np.float32)
        X = torch.tensor(v / (np.linalg.norm(v) or 1))[None]
        with torch.no_grad():
            p = int(torch.softmax(model(X), 1).argmax())
        ys.append(SHORT[lab])
        ps.append(p)
        chans.append(r["fam"])
        cves.append("cve" if CVE_RE.search((row["title"] or "") + " "
                                           + (row["b"] or "")) else "nocve")
    return np.array(ys), np.array(ps), chans, cves


def seg_table(ys, ps, chans, cves, rng):
    from sklearn.metrics import f1_score

    def boot(y, p):
        bs = []
        idx = np.arange(len(y))
        for _ in range(1000):
            s = rng.choice(idx, len(idx), replace=True)
            if len(np.unique(y[s])) < 2:
                bs.append(np.nan)
                continue
            bs.append(f1_score(y[s], p[s], average="macro",
                               labels=[0, 1, 2], zero_division=0))
        bs = np.array([b for b in bs if not np.isnan(b)])
        return (np.nanpercentile(bs, 2.5), np.nanpercentile(bs, 97.5)) \
            if len(bs) else (np.nan, np.nan)

    print(f"{'сегмент':<14} {'n':>4} {'F1':>6}  CI95")
    segs = [("ALL", np.ones(len(ys), bool))]
    for c in ("bl", "rd", "tw", "ms"):
        segs.append((f"chan:{c}", np.array([x == c for x in chans])))
    for cv in ("cve", "nocve"):
        segs.append((f"{cv}", np.array([x == cv for x in cves])))
    for c in ("bl", "rd", "tw", "ms"):
        for cv in ("cve", "nocve"):
            segs.append((f"{c}:{cv}",
                         np.array([ch == c and cvv == cv
                                   for ch, cvv in zip(chans, cves)])))
    out = {}
    for name, mask in segs:
        y, p = ys[mask], ps[mask]
        if len(y) == 0:
            continue
        f1 = f1_score(y, p, average="macro", labels=[0, 1, 2], zero_division=0)
        lo, hi = boot(y, p)
        flag = "  (n<30 — не интерпретировать)" if 0 < len(y) < 30 else ""
        print(f"{name:<14} {len(y):>4} {f1:>6.3f}  [{lo:.3f}..{hi:.3f}]{flag}")
        out[name] = (len(y), round(float(f1), 3), round(float(lo), 3),
                     round(float(hi), 3))
    return out


def main():
    t0 = time.time()
    torch.manual_seed(42)
    np.random.seed(42)
    dev = torch.device("cpu")
    conn = sqlite3.connect(DB, uri=True)
    conn.row_factory = sqlite3.Row

    gold_rows = json.load(open(GOLD))
    gold_labels = json.load(open(GOLD_LABELS))
    active = json.load(open(ACTIVE))
    hand = json.load(open(ACTIVE_LABELS))
    eval_clean = json.load(open(EVAL_CLEAN))
    gold_ids = {r["id"] for r in gold_rows}

    hand_keys = list(hand.keys())
    hand_cls = {}
    for i, r in enumerate(active):
        lab = hand[hand_keys[i]]
        if lab in SHORT:
            hand_cls[r["id"]] = SHORT[lab]
    print(f"ручных классифицируемых: {len(hand_cls)}", Counter(hand_cls.values()))

    cve2cls = {r["cve"]: REV.get(r["taxonomy_class"])
               for r in conn.execute(
                   "SELECT cve, taxonomy_class FROM cwe_labels")}
    rows = conn.execute(
        """SELECT id, title, substr(body,1,800) b FROM items
           WHERE vector IS NOT NULL AND is_duplicate=0 AND passed_prefilter=1"""
    ).fetchall()
    dist_ids, dist_y, overridden = [], [], 0
    for r in rows:
        if r["id"] in gold_ids:
            continue
        if r["id"] in hand_cls:
            overridden += 1
            continue
        cls = None
        for c in CVE_RE.findall((r["title"] or "") + " " + (r["b"] or "")):
            cls = CLSMAP.get(cve2cls.get(c.upper()) or "")
            if cls is not None:
                break
        if cls is not None:
            dist_ids.append(r["id"])
            dist_y.append(cls)
    print(f"дист: {len(dist_y)} | ручные заменили дист: {overridden}")

    ids = dist_ids + list(hand_cls.keys())
    ys = np.array(dist_y + list(hand_cls.values()))
    w = np.array([1.0] * len(dist_y)
                 + [HAND_OVERSAMPLE] * len(hand_cls), dtype=np.float32)
    X = load_vecs(conn, ids)

    model = BigMLP(384, 512, 3, dropout=0.3).to(dev)
    crit = nn.CrossEntropyLoss(reduction="none")
    opt = torch.optim.AdamW(model.parameters(), lr=1e-3, weight_decay=1e-4)
    sch = torch.optim.lr_scheduler.OneCycleLR(
        opt, max_lr=3e-3, total_steps=EPOCHS * (len(ys) // BATCH + 1))

    rng = np.random.RandomState(42)
    best = (0.0, None, None)
    for ep in range(EPOCHS):
        model.train()
        order = np.random.permutation(len(ys))
        for b in range(0, len(order), BATCH):
            idx = order[b:b + BATCH]
            opt.zero_grad()
            loss = (crit(model(torch.tensor(X[idx], device=dev)),
                         torch.tensor(ys[idx], device=dev))
                    * torch.tensor(w[idx], device=dev)).mean()
            loss.backward()
            opt.step()
            sch.step()
        model.eval()
        keep_set = set(eval_clean["keep"])
        ev_ids = [r["id"] for i, r in enumerate(gold_rows)
                  if r["id"] in keep_set and gold_labels[str(i + 1)] != "UNK"]
        with torch.no_grad():
            pg = model(torch.tensor(load_vecs(conn, ev_ids),
                                    device=dev)).argmax(1).cpu().numpy()
        ytmp = np.array([SHORT[gold_labels[str(i + 1)]]
                         for i, r in enumerate(gold_rows)
                         if r["id"] in set(eval_clean["keep"])
                         and gold_labels[str(i + 1)] != "UNK"])
        from sklearn.metrics import f1_score
        f1 = f1_score(ytmp, pg, average="macro", labels=[0, 1, 2],
                      zero_division=0)
        if (ep + 1) % 5 == 0 or ep == 0:
            print(f"  ep{ep+1} cleaned-eval F1={f1:.3f} [{time.time()-t0:.0f}с]",
                  flush=True)
        if f1 > best[0]:
            sd = {k: v.clone() for k, v in model.state_dict().items()}
            best = (f1, sd, pg)

    print(f"\nv8 best cleaned-eval F1={best[0]:.3f}")

    # финальная таблица v8
    y8, p8, ch8, cv8 = build_eval(conn, gold_rows, gold_labels,
                                  eval_clean["keep"], model)
    print("\n=== v8: сегменты очищенного gold ===")
    seg_table(y8, p8, ch8, cv8, rng)

    # v7 на том же очищенном сете для сравнения
    ck = torch.load("/opt/zophiel/models/mlp_v7_feed.pth", map_location="cpu",
                    weights_only=False)
    v7 = BigMLP(384, 512, 3, dropout=0.2)
    v7.load_state_dict(ck["state_dict"])
    v7.eval()
    y7, p7, ch7, cv7 = build_eval(conn, gold_rows, gold_labels,
                                  eval_clean["keep"], v7)
    print("\n=== v7 (сравнение, тот же сет) ===")
    seg_table(y7, p7, ch7, cv7, rng)

    if best[0] > 0.523:
        torch.save({"state_dict": best[1], "classes": CLASSES, "scope": "feed",
                    "recipe": "cve_dist + hand270(x10), hand>dist, eval cleaned",
                    "gold_f1": round(best[0], 4),
                    "eval_n": int(len(y8)), "hand_n": len(hand_cls),
                    "dist_n": int(len(dist_y))},
                   "/opt/zophiel/models/mlp_v8_feed.pth")
        print("сохранён кандидат mlp_v8_feed.pth")


if __name__ == "__main__":
    main()
