#!/usr/bin/env python3
"""Шаг 2: Модель 1 v9 — 4 класса (INF/TB/TR/UNK), трейн на трёх доменах.

Трейн:
  1. NVD-описания 272K (CVE-домен, объективные CWE-метки) — INF/TB/TR
  2. Фид-CVE-linked 8K (CVE-домен в фид-тексте) — INF/TB/TR
  3. Extended rule-LF 38K (non-CVE домен, детерминированные правила) — все 4

UNK изучается ТОЛЬКО из rule-LF (29K UNK vs 9K INF/TB/TR) — модель учится
говорить «вне таксономии» на реальном non-CVE тексте (AI-исследования,
тулины, аресты, дайджесты).

Вал: E1 v3 (297 items, заморожен) + gold-200 CVE-часть.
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
NVD_DUMP = "/opt/zophiel/data/nvd_desc_embedded.jsonl"
RULE_LABELS = "/tmp/extended_rule_labels.json"
E1_V3 = "/tmp/e1_final_v3.json"
CLASSES = ["infrastructure", "technical_boundary", "trust_boundary", "unk"]
IDX = {c: i for i, c in enumerate(CLASSES)}
SHORT = {"INF": 0, "TB": 1, "TR": 2, "UNK": 3}
CVE_RE = re.compile(r"CVE-\d{4}-\d{4,7}", re.I)
CLSMAP_CVE = {"trust_boundary": 2, "parsing_differential": 1,
              "protocol_confusion": 1, "hardware_firmware": 0,
              "supply_chain": 0, "identity_auth": 0}
EPOCHS = 40
BATCH = 256
TB_TR_OVERSAMPLE = 3  # слабые классы: 4.4K TB + 2.7K TR против 29K UNK


def load_vecs(conn, ids):
    X = np.zeros((len(ids), 384), dtype=np.float32)
    for i, iid in enumerate(ids):
        row = conn.execute("SELECT vector FROM items WHERE id=?", (iid,)).fetchone()
        if row and row[0]:
            v = np.frombuffer(row[0], dtype=np.float16).astype(np.float32)
            X[i] = v / (np.linalg.norm(v) or 1)
    return X


def main():
    t0 = time.time()
    torch.manual_seed(42)
    np.random.seed(42)
    dev = torch.device("cpu")
    conn = sqlite3.connect(DB, uri=True)
    conn.row_factory = sqlite3.Row

    # === ВАЛ СЕТ: E1 v3 ===
    e1 = json.load(open(E1_V3))
    e1_ids, e1_gold = [], []
    for part in ("cve", "nonCVE"):
        for it in e1[part]:
            lab = it.get("cls") or it.get("label")
            if lab in ("INF", "TB", "TR", "UNK"):
                e1_ids.append(it["id"])
                e1_gold.append(SHORT[lab])
    e1_X = load_vecs(conn, e1_ids)
    print(f"E1 v3 вал: {len(e1_ids)} items {Counter(e1_gold)}")

    # === ТРЕЙН: 1) NVD ===
    nvd_X, nvd_y = [], []
    for line in open(NVD_DUMP):
        d = json.loads(line)
        cls = {"infrastructure": 0, "technical_boundary": 1,
               "trust_boundary": 2}.get(d.get("collapsed_class"))
        if cls is not None:
            v = np.array(d["vector"], dtype=np.float32)
            nvd_X.append(v / (np.linalg.norm(v) or 1))
            nvd_y.append(cls)
    print(f"NVD: {len(nvd_y)} [{time.time()-t0:.0f}с]")

    # === ТРЕЙН: 2) фид-CVE-linked ===
    cve2cls = {r["cve"]: CLSMAP_CVE.get(r["taxonomy_class"])
               for r in conn.execute(
                   "SELECT cve, taxonomy_class FROM cwe_labels")}
    rule_map = {r["id"]: r["label"] for r in json.load(open(RULE_LABELS))}
    feed_cve_X_ids, feed_cve_y = [], []
    rule_X_ids, rule_y = [], []
    for r in conn.execute(
            """SELECT id, title, substr(body,1,800) b FROM items
               WHERE vector IS NOT NULL AND is_duplicate=0
                 AND passed_prefilter=1"""):
        iid = r["id"]
        if iid in set(e1_ids):
            continue  # вал исключён
        if iid in rule_map:
            rule_X_ids.append(iid)
            rule_y.append(SHORT[rule_map[iid]])
            continue
        txt = (r["title"] or "") + " " + (r["b"] or "")
        cls = None
        for c in CVE_RE.findall(txt):
            cls = cve2cls.get(c.upper())
            if cls is not None:
                break
        if cls is not None:
            feed_cve_X_ids.append(iid)
            feed_cve_y.append(cls)
    print(f"Фид-CVE: {len(feed_cve_y)} | Rule-LF: {len(rule_y)} "
          f"{Counter(rule_y)} [{time.time()-t0:.0f}с]")

    # Собираем трейн (+ oversampling TB/TR в rule-LF части)
    rule_X = load_vecs(conn, rule_X_ids)
    feed_X = load_vecs(conn, feed_cve_X_ids)
    ovs_X, ovs_y = [], []
    for x, y in zip(rule_X, rule_y):
        mult = TB_TR_OVERSAMPLE if y in (1, 2) else 1
        for _ in range(mult):
            ovs_X.append(x)
            ovs_y.append(y)
    all_X = np.concatenate([np.array(nvd_X), feed_X, np.array(ovs_X)])
    all_y = np.array(nvd_y + feed_cve_y + ovs_y)
    print(f"Итого трейн (+oversample x{TB_TR_OVERSAMPLE} TB/TR): {len(all_y)} {Counter(all_y)}")

    # === ОБУЧЕНИЕ ===
    model = BigMLP(384, 512, 4, dropout=0.3).to(dev)
    crit = nn.CrossEntropyLoss()
    opt = torch.optim.AdamW(model.parameters(), lr=1e-3, weight_decay=1e-4)
    sch = torch.optim.lr_scheduler.OneCycleLR(
        opt, max_lr=3e-3, total_steps=EPOCHS * (len(all_y) // BATCH + 1))

    from sklearn.metrics import f1_score
    best = (0.0, None)
    e1_t = torch.tensor(e1_X, device=dev)
    for ep in range(EPOCHS):
        model.train()
        order = np.random.permutation(len(all_y))
        for b in range(0, len(order), BATCH):
            i = order[b:b + BATCH]
            opt.zero_grad()
            crit(model(torch.tensor(all_X[i], device=dev)),
                 torch.tensor(all_y[i], device=dev)).backward()
            opt.step()
            sch.step()
        if (ep + 1) % 5 == 0 or ep == EPOCHS - 1:
            model.eval()
            with torch.no_grad():
                p = model(e1_t).argmax(1).cpu().numpy()
            f1 = f1_score(e1_gold, p, average="macro",
                          labels=[0, 1, 2, 3], zero_division=0)
            f1_cls = f1_score(e1_gold, p, average=None,
                              labels=[0, 1, 2, 3], zero_division=0)
            print(f"  ep{ep+1} E1-macroF1={f1:.3f} "
                  f"per-class={[round(f,2) for f in f1_cls]} "
                  f"[{time.time()-t0:.0f}с]", flush=True)
            if f1 > best[0]:
                best = (f1, {k: v.clone() for k, v in model.state_dict().items()})

    print(f"\nv9 best E1 macro-F1: {best[0]:.3f}")
    torch.save({"state_dict": best[1], "classes": CLASSES,
                "scope": "feed_with_unk", "recipe": "NVD+feedCVE+ruleLF, 4cls",
                "e1_f1": round(best[0], 4)},
               "/opt/zophiel/models/mlp_v9_unk.pth")
    print("сохранено: mlp_v9_unk.pth")


if __name__ == "__main__":
    main()
