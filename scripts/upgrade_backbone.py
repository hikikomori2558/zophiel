#!/usr/bin/env python3
"""Эксперимент с бэкбоном: bge-base (768d, 109M) против чемпиона bge-small-ft.

Честное сравнение на ОДНОМ holdout (графовые + ветка-B CVE пары):
  1. baseline: текущая принятая small-ft (чемпион registry);
  2. bge-base без дообучения;
  3. bge-base после контрастивного дообучения на тех же парах.
Принятие bge-base-ft только при строгом превосходстве над чемпионом (ТЗ 10.3),
с последующим пере-эмбеддингом корпуса.

  python scripts/upgrade_backbone.py [--steps 1200] [--batch 16]
"""

import argparse
import importlib.util
import json
import random
import sys
import time
from pathlib import Path

import numpy as np

from common import ROOT  # noqa: F401

sys.path.insert(0, str(ROOT))
from zophiel.collector.base import utcnow  # noqa: E402
from zophiel.db import connect  # noqa: E402

_spec = importlib.util.spec_from_file_location("fte", ROOT / "scripts" / "finetune_embeddings.py")
fte = importlib.util.module_from_spec(_spec)
sys.modules["fte"] = fte
_spec.loader.exec_module(fte)
_spec2 = importlib.util.spec_from_file_location("tmr", ROOT / "scripts" / "training_marathon.py")
tmr = importlib.util.module_from_spec(_spec2)
sys.modules["tmr"] = tmr
_spec2.loader.exec_module(tmr)

BASE_NAME = "BAAI/bge-base-en-v1.5"
MODEL_DIR = ROOT / "models"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--steps", type=int, default=1200)
    ap.add_argument("--batch", type=int, default=16)
    ap.add_argument("--pairs", type=int, default=50000)
    args = ap.parse_args()

    conn = connect()
    try:
        champ_path = tmr.current_model_path()
        print(f"чемпион: {champ_path}")
        texts, vecs, labels, ids = tmr.load_items(conn)
        ids_index = {iid: k for k, iid in enumerate(ids)}
        rng = random.Random(7)
        gA, gP = tmr.mine_graph_pairs(texts, vecs, labels, args.pairs // 2, rng,
                                      pos_band=(0.60, 0.93), neg_band=(0.45, 0.88))
        cA, cP = tmr.mine_cve_pairs(conn, ids_index, args.pairs - len(gA), rng)
        print(f"пар: граф {len(gA)} + ветка-B {len(cA)}")

        by_cluster = {}
        for i, c in enumerate(labels):
            by_cluster.setdefault(c, []).append(i)
        clusters = [c for c, idx in by_cluster.items() if len(idx) >= 8]
        A = [texts[i] for i in gA + cA]
        P = [texts[j] for j in gP + cP]
        N = []
        tries = 0
        while len(N) < len(A) and tries < len(A) * 30:
            tries += 1
            ca = rng.choice(clusters)
            cb = rng.choice(clusters)
            if ca == cb:
                continue
            ai = rng.choice(by_cluster[ca])
            ni = rng.choice(by_cluster[cb])
            if not (0.45 <= float(vecs[ai] @ vecs[ni]) <= 0.88):
                continue
            N.append(texts[ni])
        m = min(len(A), len(P), len(N))
        A, P, N = A[:m], P[:m], N[:m]
        hold = min(2500, m // 10)

        champ = fte.Encoder(champ_path)
        champ_acc = fte.triplet_accuracy(champ, A[:hold], P[:hold], N[:hold])
        print(f"1) чемпион small-ft: {champ_acc:.4f}", flush=True)

        base = fte.Encoder(BASE_NAME)
        base_acc = fte.triplet_accuracy(base, A[:hold], P[:hold], N[:hold])
        print(f"2) bge-base без дообучения: {base_acc:.4f}", flush=True)

        print(f"3) дообучаем bge-base: {args.steps} шагов (это долго, ~2.5-3ч на CPU)...",
              flush=True)
        t0 = time.time()
        fte.train(base, A[hold:], P[hold:], args.steps, args.batch, lr=2e-5)
        base.model.eval()
        ft_acc = fte.triplet_accuracy(base, A[:hold], P[:hold], N[:hold])
        print(f"   bge-base-ft: {ft_acc:.4f} (обучение {(time.time()-t0)/60:.0f} мин)", flush=True)

        adopted = ft_acc > max(champ_acc, base_acc) + 0.005
        out_dir = MODEL_DIR / "bge-base-ft-v1"
        if adopted:
            out_dir.mkdir(exist_ok=True)
            base.model.save_pretrained(out_dir)
            base.tok.save_pretrained(out_dir)
            print(f"ПРИНЯТО -> {out_dir}; пере-эмбеддинг корпуса", flush=True)
            rows = conn.execute(
                "SELECT id, title, body FROM items WHERE is_duplicate=0 AND passed_prefilter=1"
            ).fetchall()
            rids = [r["id"] for r in rows]
            rtexts = [((r["title"] or "") + "\n\n" + (r["body"] or ""))[:1200] for r in rows]
            t0 = time.time()
            for s in range(0, len(rids), 128):
                emb = base.encode(rtexts[s:s + 128], batch=32, grad=False)
                conn.executemany(
                    "UPDATE items SET vector = ? WHERE id = ?",
                    [(e.astype(np.float16).tobytes(), i) for i, e in zip(rids[s:s + 128], emb)])
                conn.commit()
                if s % 2560 == 0:
                    print(f"  {s + 128}/{len(rids)} "
                          f"({(s + 128) / max(time.time() - t0, 1):.0f}/с)", flush=True)
        else:
            print("ОТКЛОНЕНО: чемпион остаётся small-ft", flush=True)

        reg_path = MODEL_DIR / "embeddings_registry.json"
        reg = json.loads(reg_path.read_text())
        reg["runs"].append({
            "trained_at": utcnow(), "experiment": "backbone-bge-base",
            "pairs": int(m), "steps": args.steps,
            "small_ft_acc": round(champ_acc, 4), "base_raw_acc": round(base_acc, 4),
            "base_ft_acc": round(ft_acc, 4), "adopted": bool(adopted),
            "path": str(out_dir) if adopted else None,
        })
        reg_path.write_text(json.dumps(reg, indent=2, ensure_ascii=False))
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
