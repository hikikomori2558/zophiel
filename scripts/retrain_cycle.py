#!/usr/bin/env python3
"""Цикл переобучения фид-классификатора (v7-рецепт, автономный гейт).

Шаги:
  1. Свежий CVE-linked дист из items (как вырос корпус).
  2. Обучение кандидата (scratch BigMLP-512, рецепт победителя v7).
  3. Очистка gold-200 эвала от трейна кандидата (косинус>=0.95 + CVE-id).
  4. Сравнение кандидата с СЕРВИС-моделью НА ТОМ ЖЕ очищенном сете.
  5. Деплой только при строгом превосходстве; иначе откат/ничего.
  6. Решение + метрики — в hash-chain (llm_triage._append) и registry.

Крон: воскресенье 04:00. Ручной запуск: python scripts/retrain_cycle.py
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
from zophiel.classify import load_classifier

DB_RW = "/opt/zophiel/data/zophiel.db"
GOLD = "/tmp/sample200.json"
GOLD_LABELS = "/tmp/labels200.json"
SERVED = "/opt/zophiel/models/mlp_v7_feed.pth"
CAND = "/opt/zophiel/models/mlp_candidate.pth"
REGISTRY = "/opt/zophiel/models/registry.json"
REV = {"trust_boundary": "trust_boundary",
       "parsing_differential": "technical_boundary",
       "protocol_confusion": "technical_boundary",
       "hardware_firmware": "infrastructure",
       "supply_chain": "infrastructure",
       "identity_auth": "infrastructure"}
CLSMAP = {v: k for k, v in
          {"infrastructure": 0, "technical_boundary": 1, "trust_boundary": 2}.items()}
IDX = {"infrastructure": 0, "technical_boundary": 1, "trust_boundary": 2}
SHORT = {"INF": 0, "TB": 1, "TR": 2}
CVE_RE = re.compile(r"CVE-\d{4}-\d{4,7}", re.I)
EPOCHS = 30
BATCH = 128
COS_THRESHOLD = 0.95


def vec(conn, iid):
    r = conn.execute("SELECT vector FROM items WHERE id=?", (iid,)).fetchone()
    v = np.frombuffer(r[0], dtype=np.float16).astype(np.float32)
    return v / (np.linalg.norm(v) or 1)


def main():
    t0 = time.time()
    torch.manual_seed(42)
    np.random.seed(42)
    conn = sqlite3.connect(f"file:{DB_RW}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row

    # 1) свежий дист
    cve2cls = {r["cve"]: REV.get(r["taxonomy_class"])
               for r in conn.execute(
                   "SELECT cve, taxonomy_class FROM cwe_labels")}
    gold_rows = json.load(open(GOLD))
    gold_labels = json.load(open(GOLD_LABELS))
    gold_ids = {r["id"] for r in gold_rows}
    hand_ids = {r["id"] for r in json.load(open("/tmp/active300.json"))}
    dist_ids, dist_y, train_cves = [], [], set()
    for r in conn.execute(
            """SELECT id, title, substr(body,1,800) b FROM items
               WHERE vector IS NOT NULL AND is_duplicate=0
                 AND passed_prefilter=1"""):
        if r["id"] in gold_ids or r["id"] in hand_ids:
            continue
        txt = (r["title"] or "") + " " + (r["b"] or "")
        cls = None
        for c in CVE_RE.findall(txt):
            train_cves.add(c.upper())
            if cls is None:
                cls = IDX[cve2cls[c.upper()]] if cve2cls.get(c.upper()) else None
        if cls is not None:
            dist_ids.append(r["id"])
            dist_y.append(cls)
    print(f"дист: {len(dist_y)} {Counter(dist_y)} [{time.time()-t0:.0f}с]", flush=True)

    # 2) кандидат (рецепт v7)
    X = np.zeros((len(dist_ids), 384), dtype=np.float32)
    for i, iid in enumerate(dist_ids):
        X[i] = vec(conn, iid)
    y = np.array(dist_y)
    cand = BigMLP(384, 512, 3, dropout=0.3)
    crit = nn.CrossEntropyLoss()
    opt = torch.optim.AdamW(cand.parameters(), lr=1e-3, weight_decay=1e-4)
    sch = torch.optim.lr_scheduler.OneCycleLR(
        opt, max_lr=3e-3, total_steps=EPOCHS * (len(y) // BATCH + 1))
    for ep in range(EPOCHS):
        cand.train()
        order = np.random.permutation(len(y))
        for b in range(0, len(order), BATCH):
            i = order[b:b + BATCH]
            opt.zero_grad()
            crit(cand(torch.tensor(X[i])), torch.tensor(y[i])).backward()
            opt.step()
            sch.step()
    cand.eval()

    # 3) очистка эвала от трейна кандидата
    T = torch.tensor(X)
    keep, n_cos, n_cve = [], 0, 0
    for r in gold_rows:
        v = torch.tensor(vec(conn, r["id"]))
        if (T @ v).max().item() >= COS_THRESHOLD:
            n_cos += 1
            continue
        row = conn.execute(
            "SELECT title, substr(body,1,800) b FROM items WHERE id=?",
            (r["id"],)).fetchone()
        item_cves = {c.upper() for c in CVE_RE.findall(
            (row["title"] or "") + " " + (row["b"] or ""))}
        if item_cves & train_cves:
            n_cve += 1
            continue
        keep.append(r["id"])
    print(f"эвал: {len(keep)} чистых (cos-выброшено {n_cos}, cve-выброшено {n_cve})")

    # 4) сравнение на одном сете
    served_model, served_meta = load_classifier()
    ys, p_served, p_cand = [], [], []
    for i, r in enumerate(gold_rows):
        if r["id"] not in set(keep) or gold_labels[str(i + 1)] == "UNK":
            continue
        x = torch.tensor(vec(conn, r["id"]))[None]
        with torch.no_grad():
            p_served.append(int(np.argmax(
                served_model.predict_proba(x.numpy()), axis=1)[0]))
            p_cand.append(int(torch.softmax(cand(x), 1).argmax()))
        ys.append(SHORT[gold_labels[str(i + 1)]])
    from sklearn.metrics import f1_score

    def macro(y, p):
        return f1_score(y, p, average="macro", labels=[0, 1, 2],
                        zero_division=0)

    f1_s = macro(ys, p_served)
    f1_c = macro(ys, p_cand)
    n = len(ys)
    print(f"на одном сете (n={n}): served={f1_s:.3f} candidate={f1_c:.3f}")

    # 5) гейт: парный bootstrap + минимальный отрыв; малый эвал -> ручное
    rng = np.random.RandomState(42)
    idx_all = np.arange(n)
    deltas = []
    for _ in range(2000):
        smp = rng.choice(idx_all, n, replace=True)
        deltas.append(macro(np.array(ys)[smp], np.array(p_cand)[smp])
                      - macro(np.array(ys)[smp], np.array(p_served)[smp]))
    deltas = np.array(deltas)
    p_win = float((deltas > 0).mean())
    delta = f1_c - f1_s
    # CP-A0: метрика gold-200 = AGREEMENT -> автодеплой запрещён до M1-E1-F1
    if n < 150 or True:  # R2: гейт не может опираться на AGREEMENT
        decision_kind = "manual_review"
        deployed = False
        reason = ("CP-A0/R2: метрика gold-200 статуса AGREEMENT — автодеплой "
                  "запрещён до создания эталона E1 (M1-E1-F1); "
                  f"n={n}, Δ={delta:.3f}, P(Δ>0)={p_win:.2f} для справки")
    print(f"гейт [{decision_kind}]: {reason}")
    decision = {
        "type": "retrain_cycle_record",
        "decision": decision_kind,
        "gate_reason": reason,
        "delta_f1": round(float(delta), 4),
        "p_cand_wins_bootstrap": round(p_win, 3),
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "dist_n": int(len(dist_y)),
        "eval_clean_n": int(len(ys)),
        "dropped_cos": n_cos, "dropped_cve": n_cve,
        "served_f1": round(float(f1_s), 4),
        "candidate_f1": round(float(f1_c), 4),
        "deployed": bool(deployed),
    }
    if deployed:
        torch.save({"state_dict": cand.state_dict(),
                    "classes": ["infrastructure", "technical_boundary",
                                "trust_boundary"],
                    "scope": "feed", "recipe": "retrain_cycle: cve_dist scratch",
                    "gold_f1": round(float(f1_c), 4), "eval_n": int(len(ys)),
                    "dist_n": int(len(dist_y))}, CAND)
        # атомарная замена: кандидат становится сервимым
        import os
        os.replace(CAND, SERVED)
        reg = json.load(open(REGISTRY))
        reg["models"].append({
            "version": 7, "type": "mlp_v7_feed", "scope": "feed",
            "path": SERVED, "gold_f1": round(float(f1_c), 4),
            "eval_n": int(len(ys)), "dist_n": int(len(dist_y)),
            "trained_at": decision["ts"], "status": "accepted",
            "note": "retrain_cycle autodeploy"})
        tmp = REGISTRY + ".tmp"
        with open(tmp, "w") as f:
            json.dump(reg, f, indent=1, default=float)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, REGISTRY)
        print("ДЕПЛОЙ: кандидат стал сервимым")
    else:
        print("ОТКАТ: сервимся прежней моделью")

    # 6) решение в цепь + git
    import llm_triage as lt

    lt._append(decision)
    lt._git_commit("retrain-cycle")
    print("решение записано в hash-chain")


if __name__ == "__main__":
    main()
