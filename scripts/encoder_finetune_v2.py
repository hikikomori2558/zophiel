#!/usr/bin/env python3
"""Энкодер-файнтюн v2: bge-small-en-v1.5 на multi-domain contrastive.

Цель: TB/TR в non-CVE. Проблема — энкодер обучен на NVD-описаниях;
новостные заголовки («Authentication bypass in EOL Proxmox») эмбеддятся
ближе к incident-текстам (INF), чем к механике (TR). Файнтюн сдвигает
эмбеддинговое пространство так, чтобы механика-слова весили больше
контекста-события.

Трейн (контрастивные пары):
  positive: (CVE-linked фид, NVD-описание того же CVE) — та же уязвимость,
            разные домены
  positive: (rule-LF TB/TR item, другой rule-LF TB/TR item) — одна механика
  negative: (rule-LF TB, rule-LF TR) — разная механика
  negative: (rule-LF UNK, любой класс) — вне таксономии ≠ класс

Модель: bge-small-en-v1.5 (33M) + TripletLoss на CLS-эмбеддингах.
Вал: E1 v3 nonCVE (TB/TR F1 через MLP-512 поверх новых эмбеддингов).
"""
import json
import random
import re
import sqlite3
import sys
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
from transformers import AutoModel, AutoTokenizer

ROOT = Path("~/analitics/zophiel")
MODEL_DIR = ROOT / "models/bge-small-ft-v1"
DB = ROOT / "data/zophiel.db"
RULE_LABELS = ROOT / "data" / "extended_rule_labels.json"
NVD_LABELED = ROOT / "data/ml/nvd_labeled_full.jsonl"   # CVE -> class (+text описаний)
E1_LOCAL = ROOT / "docs/artifacts_e1_final_v3.json"     # эталон для валидации



CVE_RE = re.compile(r"CVE-\d{4}-\d{4,7}", re.I)
CLSMAP_CVE = {"trust_boundary": "TR", "parsing_differential": "TB",
              "protocol_confusion": "TB", "hardware_firmware": "INF",
              "supply_chain": "INF", "identity_auth": "INF"}

EPOCHS = 3
# Память: у Mac 16 ГБ ОБЩЕЙ памяти (GPU делит её с системой), поэтому
# микробатч маленький, а эффективный батч добирается накоплением градиента.
# Каждый триплет = 3 последовательности, у каждой сохраняются активации.
BATCH = 6            # микробатч: 6 триплетов = 18 последовательностей за шаг
ACCUM_STEPS = 8     # эффективный батч = 6 * 8 = 48 триплетов
MAX_LEN = 128        # p99 реальной длины текстов = 121 токен (256 было вдвое лишним)
LR = 2e-5
MARGIN = 0.3
MAX_TRIPLES = 30000


def main():
    t0 = time.time()
    random.seed(42)
    torch.manual_seed(42)
    dev = torch.device("mps" if torch.backends.mps.is_available() else "cpu")

    # === Сбор данных ===
    # CVE -> класс берём из nvd_labeled_full.jsonl (тот же маппинг, что и
    # cwe_labels на debian, но воспроизводимо лежит в репо). Заодно собираем
    # тексты NVD-описаний: они дают второй домен для контрастивных пар.
    cve2cls, nvd_text = {}, {}
    for line in open(NVD_LABELED):
        d = json.loads(line)
        cve = d.get("cve")
        if cve and cve not in cve2cls:
            cve2cls[cve] = CLSMAP_CVE.get(d.get("taxonomy_class"))
            desc = (d.get("description") or "").strip()
            if len(desc) >= 40:
                nvd_text[cve] = desc[:512]
    print(f"Маппинг CVE->класс: {len(cve2cls)}, с текстом описания: {len(nvd_text)}")
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    feed_cve = []
    for r in conn.execute(
            """SELECT title, substr(body,1,300) b FROM items
               WHERE vector IS NOT NULL AND is_duplicate=0
                 AND passed_prefilter=1"""):
        txt = (r["title"] or "") + " " + (r["b"] or "")
        m = CVE_RE.search(txt)
        if m:
            cls = cve2cls.get(m.group(0).upper())
            if cls:
                feed_cve.append((txt[:512], m.group(0).upper(), cls))
    print(f"Фид-CVE: {len(feed_cve)}")

    # Rule-LF items: (text, class) — TB/TR/INF/UNK, детерминированные метки
    rule = json.load(open(RULE_LABELS))
    rule_by_class = {"INF": [], "TB": [], "TR": [], "UNK": []}
    rule_map = {r["id"]: r["label"] for r in rule}
    for r in conn.execute(
            """SELECT id, title, substr(body,1,300) b FROM items
               WHERE vector IS NOT NULL AND is_duplicate=0
                 AND passed_prefilter=1"""):
        lab = rule_map.get(r["id"])
        if lab:
            rule_by_class[lab].append(((r["title"] or "") + " " + (r["b"] or ""))[:512])
    for k, v in rule_by_class.items():
        print(f"  rule-LF {k}: {len(v)}")

    # === Построение триплетов ===
    # Три семейства, каждое закрывает свою задачу:
    #  (a) КРОСС-ДОМЕН: якорь = новостной фид про CVE, positive = NVD-описание
    #      того же CVE, negative = NVD-описание CVE другого класса.
    #      Учит: «форма подачи» неважна, важна механика. Это главный рычаг
    #      для TB/TR в non-CVE — та самая связка, которой не хватало.
    #  (b) ВНУТРИ-ДОМЕН фид-CVE: positive = другой фид того же класса,
    #      negative = фид другого класса.
    #  (c) RULE-LF: positive = другой item того же класса; negative —
    #      наполовину UNK, наполовину другой класс (чтобы TB и TR не слипались).
    triples = []
    by_cls = {}
    for txt, cve, cls in feed_cve:
        by_cls.setdefault(cls, []).append((txt, cve))

    CLS3 = ("INF", "TB", "TR")
    # индекс «класс -> CVE, у которых есть NVD-описание», строится один раз
    nvd_by_cls = {c: [] for c in CLS3}
    for cve, cls in cve2cls.items():
        if cls and cve in nvd_text:
            nvd_by_cls[cls].append(cve)
    # (a) кросс-домен — по всем фид-CVE, у которых есть описание в NVD
    n_cross = 0
    for txt, cve, cls in feed_cve:
        pos = nvd_text.get(cve)
        if not pos:
            continue
        other = random.choice([c for c in CLS3 if c != cls])
        cands = nvd_by_cls.get(other)
        if not cands:
            continue
        neg = nvd_text[random.choice(cands)]
        triples.append((txt[:512], pos[:512], neg[:512]))
        n_cross += 1
    print(f"  (a) кросс-домен фид<->NVD: {n_cross}")

    # (b) внутри-домен фид-CVE
    n_feed = 0
    for cls in CLS3:
        items = [t for t, _ in by_cls.get(cls, [])]
        if len(items) < 2:
            continue
        for txt in items:
            if random.random() > 0.35:
                continue
            pos = random.choice(items)
            other = random.choice([c for c in CLS3 if c != cls])
            if pos != txt and by_cls.get(other):
                neg = random.choice([t for t, _ in by_cls[other]])
                triples.append((txt[:512], pos[:512], neg[:512]))
                n_feed += 1
    print(f"  (b) внутри-домен фид-CVE: {n_feed}")

    # (c) rule-LF: TB/TR/INF против UNK + друг против друга
    n_rule = 0
    for cls in ("TB", "TR", "INF"):
        items = rule_by_class[cls]
        if not items or not rule_by_class["UNK"]:
            continue
        for txt in items[:2500]:
            if random.random() > 0.5:
                continue
            pos = random.choice(items)
            if pos == txt:
                continue
            # половина негативов — UNK, половина — другой класс (TB vs TR важно различать)
            if random.random() < 0.5:
                neg = random.choice(rule_by_class["UNK"])
            else:
                other = random.choice([c for c in ("TB", "TR", "INF") if c != cls])
                if rule_by_class[other]:
                    neg = random.choice(rule_by_class[other])
                else:
                    continue
            triples.append((txt[:512], pos[:512], neg[:512]))
            n_rule += 1
    print(f"  (c) rule-LF: {n_rule}")

    random.shuffle(triples)
    triples = triples[:MAX_TRIPLES]
    print(f"Триплетов: {len(triples)}")

    # === Модель ===
    tok = AutoTokenizer.from_pretrained(str(MODEL_DIR))
    enc = AutoModel.from_pretrained(str(MODEL_DIR)).to(dev)
    loss_fn = nn.TripletMarginLoss(margin=MARGIN)
    opt = torch.optim.AdamW(enc.parameters(), lr=LR, weight_decay=1e-4)

    def embed(texts):
        batch_enc = tok(texts, padding=True, truncation=True, max_length=MAX_LEN,
                        return_tensors="pt").to(dev)
        with torch.no_grad() if not enc.training else torch.enable_grad():
            out = enc(**batch_enc).last_hidden_state[:, 0]
            return torch.nn.functional.normalize(out, dim=-1)

    n_batches = (len(triples) + BATCH - 1) // BATCH
    print(f"Шагов на эпоху: {n_batches} (микробатч {BATCH}, "
          f"эффективный батч {BATCH * ACCUM_STEPS})", flush=True)
    for ep in range(EPOCHS):
        total = 0.0
        n = 0
        enc.train()
        opt.zero_grad()
        for b in range(0, len(triples), BATCH):
            batch = triples[b:b + BATCH]
            anchors = [t[0] for t in batch]
            poss = [t[1] for t in batch]
            negs = [t[2] for t in batch]
            all_emb = embed(anchors + poss + negs)
            k = len(batch)
            a_, p_, ne_ = all_emb[:k], all_emb[k:2 * k], all_emb[2 * k:]
            # масштабируем под накопление, чтобы градиент соответствовал эффективному батчу
            loss = loss_fn(a_, p_, ne_) / ACCUM_STEPS
            loss.backward()
            total += loss.item() * ACCUM_STEPS
            n += 1
            # шаг оптимизатора раз в ACCUM_STEPS микробатчей
            if (b // BATCH + 1) % ACCUM_STEPS == 0 or b + BATCH >= len(triples):
                torch.nn.utils.clip_grad_norm_(enc.parameters(), 1.0)
                opt.step()
                opt.zero_grad()
            if (b // BATCH + 1) % 200 == 0:
                print(f"    ep{ep+1} шаг {b // BATCH + 1}/{n_batches} "
                      f"loss={total / n:.4f} [{time.time() - t0:.0f}с]", flush=True)
        print(f"  ep{ep+1}/{EPOCHS} loss={total / n:.4f} [{time.time() - t0:.0f}с]",
              flush=True)

    # === Валидация: 1-NN leave-one-out на E1 v3 nonCVE (TB/TR/INF, без UNK) ===
    # Старый энкодер уже не в памяти — меряем только новый, а базу берём из
    # зафиксированных цифр v9.1 (nonCVE TB 0.40 / TR 0.31 / INF 0.75).
    e1 = json.load(open(E1_LOCAL))
    conn2 = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    conn2.row_factory = sqlite3.Row
    rows = []
    for it in e1["nonCVE"]:
        if it["label"] == "UNK":
            continue
        r = conn2.execute(
            "SELECT title, substr(body,1,300) b FROM items WHERE id=?",
            (it["id"],)).fetchone()
        if not r:
            continue
        rows.append((((r["title"] or "") + " " + (r["b"] or ""))[:512],
                     it["label"]))
    enc.eval()
    embs = []
    for b in range(0, len(rows), 32):
        chunk = [t for t, _ in rows[b:b + 32]]
        with torch.no_grad():
            embs.append(embed(chunk).cpu().numpy())
    embs = np.concatenate(embs)
    labs = np.array([l for _, l in rows])
    sim = embs @ embs.T
    np.fill_diagonal(sim, -2.0)
    pred = labs[sim.argmax(1)]
    # Валидация обязана отказаться работать на неполной выборке.
    # На Mac в локальной БД есть лишь малая часть эталона (она собрана на
    # сервере из более поздней БД); печатать метрику по 4 записям одного
    # класса — это шум, выданный за результат.
    from collections import Counter
    from sklearn.metrics import f1_score
    dist = Counter(labs)
    MIN_PER_CLASS = 15          # ниже этого F1 класса не интерпретируем
    need = ["INF", "TB", "TR"]
    missing = [c for c in need if dist.get(c, 0) < MIN_PER_CLASS]
    have_total = len(labs)
    expected_total = sum(1 for it in e1["nonCVE"] if it["label"] != "UNK")
    print("=== 1-NN на E1 v3 nonCVE (новый энкодер) ===")
    print(f"  записей найдено: {have_total} из {expected_total} эталонных; "
          f"состав: {dict(dist)}")
    result = {"n": int(have_total), "expected_n": int(expected_total),
              "dist": {k: int(v) for k, v in dist.items()}, "valid": False}
    if missing:
        print(f"  НЕВАЛИДНО: классов с n<{MIN_PER_CLASS}: {missing}. "
              f"Полный эталон находится на сервере; оценка требует его БД.")
        print("  Метрика НЕ посчитана — выборка не представляет эталон.")
    else:
        f1c = f1_score(labs, pred, average=None, labels=need, zero_division=0)
        print(f"  F1 по классу: INF={f1c[0]:.2f} TB={f1c[1]:.2f} TR={f1c[2]:.2f}")
        result.update({"valid": True, "f1": {c: float(f)
                      for c, f in zip(need, f1c)}})
    json.dump(result, open(ROOT / "data/ml/encoder_ft_v2_eval.json", "w"))

    # === Сохранение ===
    out_dir = ROOT / "models/bge-small-ft-v2"
    out_dir.mkdir(exist_ok=True)
    enc.save_pretrained(str(out_dir))
    tok.save_pretrained(str(out_dir))
    print(f"Сохранено: {out_dir}")


if __name__ == "__main__":
    main()
