#!/usr/bin/env python3
"""Контрастивное дообучение bge-small на графовых парах (план п.9, Training Tier на CPU).

Данные (self-supervised из собственной кластеризации): позитивы — пары одного кластера
с cos 0.55-0.95 (трудные), негативы — кросс-кластерные с cos 0.50-0.90.
Обучение: MNRL (in-batch negatives), 1 эпоха, max_len 128, CPU.
Валидация (ТЗ 10.3): holdout-пары, метрика — triplet-accuracy (anchor ближе к своему
позитиву, чем к негативу). Замена продакшен-модели ТОЛЬКО при строгом улучшении.
При успехе и --reembed: полный пере-эмбеддинг корпуса новой моделью (float16).

  python scripts/finetune_embeddings.py [--pairs 40000] [--reembed]
"""

import argparse
import json
import random
import time

import numpy as np

from common import ROOT  # noqa: F401

from zophiel import config
from zophiel.collector.base import utcnow
from zophiel.db import connect

MODEL_DIR = ROOT / "models"
BASE_NAME = "BAAI/bge-small-en-v1.5"


def load_texts_and_clusters(conn):
    run = conn.execute(
        "SELECT run_id FROM graph_runs WHERE json_extract(params, '$.period') IS NULL "
        "ORDER BY n_items DESC, built_at DESC LIMIT 1").fetchone()
    rows = conn.execute(
        f"""SELECT gc.cluster, i.id, i.title, i.body, i.vector
            FROM graph_clusters gc JOIN items i ON i.id = gc.item_id
            WHERE gc.run_id = '{run["run_id"]}' AND i.passed_prefilter = 1
              AND i.vector IS NOT NULL""").fetchall()
    texts, vecs, labels = [], [], []
    for r in rows:
        t = (r["title"] or "").strip()
        if not t:
            continue
        texts.append(t + "\n" + (r["body"] or "")[:256])
        v = np.frombuffer(r["vector"], dtype=np.float16).astype(np.float32)
        n = np.linalg.norm(v)
        vecs.append(v / n if n else v)
        labels.append(r["cluster"])
    return texts, np.vstack(vecs), np.array(labels)


def build_triplets(texts, vecs, labels, n_pairs, seed=42):
    rng = random.Random(seed)
    by_cluster = {}
    for i, c in enumerate(labels):
        by_cluster.setdefault(c, []).append(i)
    clusters = [c for c, idx in by_cluster.items() if len(idx) >= 8]

    def cos(i, j):
        return float(vecs[i] @ vecs[j])

    anchors, poss, negs = [], [], []
    tries = 0
    while len(anchors) < n_pairs and tries < n_pairs * 30:
        tries += 1
        ca = rng.choice(clusters)
        i, j = rng.sample(by_cluster[ca], 2)
        s = cos(i, j)
        if not (0.55 <= s <= 0.95):
            continue
        cb = rng.choice(clusters)
        while cb == ca:
            cb = rng.choice(clusters)
        k = rng.choice(by_cluster[cb])
        sk = cos(i, k)
        if not (0.40 <= sk <= 0.90):
            continue
        anchors.append(i); poss.append(j); negs.append(k)
    return np.array(anchors), np.array(poss), np.array(negs)


class Encoder:
    def __init__(self, name_or_path):
        import torch
        from transformers import AutoModel, AutoTokenizer

        self.torch = torch
        self.tok = AutoTokenizer.from_pretrained(name_or_path)
        self.model = AutoModel.from_pretrained(name_or_path)
        self.model.eval()

    def encode(self, texts, batch=64, grad=False, max_len=128):
        import torch

        out = []
        self.model.train(grad)
        with torch.set_grad_enabled(grad):
            for s in range(0, len(texts), batch):
                enc = self.tok(texts[s:s + batch], padding=True, truncation=True,
                               max_length=max_len, return_tensors="pt")
                cls = self.model(**enc).last_hidden_state[:, 0]  # CLS-пулинг (bge)
                cls = torch.nn.functional.normalize(cls, dim=-1)
                out.append(cls.detach())
        return self.torch.cat(out).numpy()


def triplet_accuracy(encoder, A, P, N):
    ea = encoder.encode(A)
    ep = encoder.encode(P)
    en = encoder.encode(N)
    sp = (ea * ep).sum(1)
    sn = (ea * en).sum(1)
    return float((sp > sn).mean())


def train(encoder, A, P, steps, batch, lr, log_every=50):
    import torch

    torch.set_num_threads(4)
    opt = torch.optim.AdamW(encoder.model.parameters(), lr=lr)
    n = len(A)
    idx = np.arange(n)
    rng = np.random.default_rng(42)
    for step in range(steps):
        chosen = rng.choice(idx, size=batch, replace=False)
        texts = [A[i] for i in chosen] + [P[i] for i in chosen]
        enc = encoder.tok(texts, padding=True, truncation=True, max_length=128,
                          return_tensors="pt")
        emb = encoder.model(**enc).last_hidden_state[:, 0]
        emb = torch.nn.functional.normalize(emb, dim=-1)
        e_a, e_p = emb[:batch], emb[batch:]
        logits = e_a @ e_p.T / 0.05  # in-batch negatives
        labels_t = torch.arange(batch)
        loss = torch.nn.functional.cross_entropy(logits, labels_t)
        opt.zero_grad()
        loss.backward()
        opt.step()
        if step % log_every == 0:
            print(f"  step {step}/{steps} loss={loss.item():.4f}", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pairs", type=int, default=40000)
    ap.add_argument("--steps", type=int, default=1200)
    ap.add_argument("--batch", type=int, default=32)
    ap.add_argument("--reembed", action="store_true")
    args = ap.parse_args()

    conn = connect()
    try:
        print("Загрузка корпуса и кластеров...")
        texts, vecs, labels = load_texts_and_clusters(conn)
        print(f"items: {len(texts)}, кластеров: {len(set(labels))}")
        ai, pi, ni = build_triplets(texts, vecs, labels, args.pairs)
        print(f"триплетов: {len(ai)}")
        A = [texts[i] for i in ai]; P = [texts[i] for i in pi]; N = [texts[i] for i in ni]

        hold = min(3000, len(A) // 10)
        holdA, holdP, holdN = A[:hold], P[:hold], N[:hold]
        trA, trP = A[hold:], P[hold:]

        enc = Encoder(BASE_NAME)
        print("Базовая валидация...")
        base_acc = triplet_accuracy(enc, holdA, holdP, holdN)
        print(f"baseline triplet-acc: {base_acc:.4f}")

        print(f"Обучение: {args.steps} шагов, batch={args.batch} ...")
        t0 = time.time()
        train(enc, trA, trP, args.steps, args.batch, lr=2e-5)
        print(f"обучение заняло {(time.time()-t0)/60:.1f} мин")

        enc.model.eval()
        ft_acc = triplet_accuracy(enc, holdA, holdP, holdN)
        print(f"finetuned triplet-acc: {ft_acc:.4f} (baseline {base_acc:.4f})")

        adopted = ft_acc > base_acc + 0.005
        MODEL_DIR.mkdir(exist_ok=True)
        reg_path = MODEL_DIR / "embeddings_registry.json"
        reg = json.loads(reg_path.read_text()) if reg_path.exists() else {"runs": []}
        out_dir = MODEL_DIR / "bge-small-ft-v1"
        if adopted:
            out_dir.mkdir(exist_ok=True)
            enc.model.save_pretrained(out_dir)
            enc.tok.save_pretrained(out_dir)
            print(f"ПРИНЯТО: модель сохранена {out_dir}")
        else:
            print("ОТКЛОНЕНО: базовая модель не хуже (ТЗ 10.3)")
        reg["runs"].append({
            "trained_at": utcnow(), "pairs": int(len(ai)), "steps": args.steps,
            "baseline_acc": round(base_acc, 4), "ft_acc": round(ft_acc, 4),
            "adopted": bool(adopted), "path": str(out_dir) if adopted else None,
        })
        reg_path.write_text(json.dumps(reg, indent=2, ensure_ascii=False))

        if adopted and args.reembed:
            print("\nПере-эмбеддинг корпуса новой моделью...")
            rows = conn.execute(
                """SELECT id, title, body FROM items
                   WHERE vector IS NOT NULL AND is_duplicate = 0 AND passed_prefilter = 1"""
            ).fetchall()
            ids = [r["id"] for r in rows]
            batch_texts = [(r["title"] or "") + "\n\n" + (r["body"] or "") for r in rows]
            batch_texts = [t[:1200] for t in batch_texts]
            done = 0
            t0 = time.time()
            for s in range(0, len(ids), 256):
                emb = enc.encode(batch_texts[s:s + 256], batch=64, grad=False)
                conn.executemany(
                    "UPDATE items SET vector = ? WHERE id = ?",
                    [(e.astype(np.float16).tobytes(), i)
                     for i, e in zip(ids[s:s + 256], emb)],
                )
                conn.commit()
                done += len(ids[s:s + 256])
                if s % 5120 == 0:
                    rate = done / max(time.time() - t0, 1)
                    print(f"  {done}/{len(ids)} ({rate:.0f}/с)", flush=True)
            print("Пере-эмбеддинг завершён; новизну пересчитает следующий maintain")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
