#!/usr/bin/env python3
"""Марафон дообучения (8-часовой цикл): раунды с веткой B нативно в парах.

Каждый раунд:
  1. Добыча пар из ДВУХ источников надзора:
     a) графовый (self-supervised): same-cluster позитивы, кросс-кластерные негативы;
     b) ВЕТКА B (телеметрический надзор): items, связанные enrichment с ОДНИМ
        подтверждённым CVE (KEV или EPSS>=0.5), — позитивы: разные тексты об одном
        реально эксплуатируемом CVE семантически эквивалентны; негативы — другой CVE.
  2. Holdout-валидация текущей принятой модели (базлайн раунда).
  3. Обучение от ТЕКУЩЕЙ принятой модели (не от базы) — прогрессивное уточнение.
  4. Принятие строго по улучшению holdout (ТЗ 10.3); registry дополняется статистикой
     ветки B (доля CVE-пар).
  5. При принятии: полный пере-эмбеддинг -> семантическая дедупликация -> новизна ->
     пересборка графа (следующий раунд добывает пары уже из лучшей структуры).
Ранний стоп: раунд без улучшения.

  python scripts/training_marathon.py --rounds 4 --steps 2500 --pairs 60000
"""

import argparse
import importlib.util
import json
import random
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

from common import ROOT  # noqa: F401

sys.path.insert(0, str(ROOT))
from zophiel.collector.base import utcnow  # noqa: E402
from zophiel.db import connect  # noqa: E402

# переиспользуем проверенные куски finetune_embeddings
_spec = importlib.util.spec_from_file_location("fte", ROOT / "scripts" / "finetune_embeddings.py")
fte = importlib.util.module_from_spec(_spec)
sys.modules["fte"] = fte
_spec.loader.exec_module(fte)

MODEL_DIR = ROOT / "models"


def current_model_path():
    reg = MODEL_DIR / "embeddings_registry.json"
    runs = json.loads(reg.read_text()).get("runs", []) if reg.exists() else []
    adopted = [r for r in runs if r.get("adopted") and r.get("path")]
    return adopted[-1]["path"] if adopted else fte.BASE_NAME


def load_items(conn):
    run = conn.execute(
        "SELECT run_id FROM graph_runs WHERE json_extract(params, '$.period') IS NULL "
        "ORDER BY n_items DESC, built_at DESC LIMIT 1").fetchone()
    rows = conn.execute(
        f"""SELECT gc.cluster, i.id, i.title, i.body, i.vector FROM graph_clusters gc
            JOIN items i ON i.id = gc.item_id
            WHERE gc.run_id = '{run["run_id"]}' AND i.passed_prefilter = 1
              AND i.vector IS NOT NULL""").fetchall()
    texts, vecs, labels, ids = [], [], [], []
    for r in rows:
        t = (r["title"] or "").strip()
        if not t:
            continue
        texts.append(t + "\n" + (r["body"] or "")[:256])
        v = np.frombuffer(r["vector"], dtype=np.float16).astype(np.float32)
        n = np.linalg.norm(v)
        vecs.append(v / n if n else v)
        labels.append(r["cluster"])
        ids.append(r["id"])
    return texts, np.vstack(vecs), np.array(labels), np.array(ids)


def mine_graph_pairs(texts, vecs, labels, n, rng, pos_band, neg_band):
    by_cluster = {}
    for i, c in enumerate(labels):
        by_cluster.setdefault(c, []).append(i)
    clusters = [c for c, idx in by_cluster.items() if len(idx) >= 8]
    A, P = [], []
    tries = 0
    while len(A) < n and tries < n * 30:
        tries += 1
        c = rng.choice(clusters)
        i, j = rng.sample(by_cluster[c], 2)
        if not (pos_band[0] <= float(vecs[i] @ vecs[j]) <= pos_band[1]):
            continue
        A.append(i); P.append(j)
    return A, P


def mine_cve_pairs(conn, ids_index, n, rng):
    """Ветка B: пары items по одному подтверждённому CVE (KEV/EPSS) — теленадзор."""
    rows = conn.execute(
        """SELECT e.item_id, e.cve FROM enrichment e JOIN cve_facts f ON f.cve = e.cve
           WHERE e.cve != '' AND (f.kev_date IS NOT NULL OR (f.epss IS NOT NULL AND f.epss >= 0.5))
           ORDER BY e.cve""").fetchall()
    by_cve = {}
    for r in rows:
        if r["item_id"] in ids_index:
            by_cve.setdefault(r["cve"], []).append(ids_index[r["item_id"]])
    groups = [(c, idx) for c, idx in by_cve.items() if len(idx) >= 2]
    if not groups:
        return [], []
    A, P = [], []
    tries = 0
    while len(A) < n and tries < n * 40:
        tries += 1
        c1, idx1 = rng.choice(groups)
        c2, idx2 = rng.choice(groups)
        if c1 == c2 or not idx1 or not idx2:
            continue
        i = rng.choice(idx1)
        j = rng.choice(idx1)  # позитив: тот же CVE
        if i == j:
            continue
        A.append(i); P.append(j)
    return A, P


def run(script, *args):
    print(f"\n$ scripts/{script} {' '.join(map(str, args))}", flush=True)
    p = subprocess.run([sys.executable, str(ROOT / "scripts" / script)] + [str(a) for a in args],
                       cwd=str(ROOT), capture_output=True, text=True)
    tail = [l for l in (p.stdout + p.stderr).splitlines()
            if "warn" not in l.lower() and "sims =" not in l][-6:]
    print("\n".join("  " + l for l in tail), flush=True)
    return p.returncode


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=4)
    ap.add_argument("--steps", type=int, default=2500)
    ap.add_argument("--pairs", type=int, default=60000)
    ap.add_argument("--batch", type=int, default=32)
    args = ap.parse_args()

    conn = connect()
    try:
        history = []
        for rnd in range(1, args.rounds + 1):
            print(f"\n{'='*20} РАУНД {rnd}/{args.rounds} {'='*20}", flush=True)
            model_path = current_model_path()
            print(f"стартовая модель: {model_path}")

            texts, vecs, labels, ids = load_items(conn)
            ids_index = {iid: k for k, iid in enumerate(ids)}
            rng = random.Random(1000 + rnd)

            n_graph = args.pairs // 2
            gA, gP = mine_graph_pairs(texts, vecs, labels, n_graph, rng,
                                      pos_band=(0.60, 0.93), neg_band=(0.45, 0.88))
            cA, cP = mine_cve_pairs(conn, ids_index, args.pairs - len(gA), rng)
            print(f"пар: графовых {len(gA)}, ветка-B (CVE) {len(cA)}")

            # негативы: кросс-кластерные той же полосы близости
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
                ai = rng.choice(by_cluster[ca])
                cb = rng.choice(clusters)
                if cb == ca:
                    continue
                ni = rng.choice(by_cluster[cb])
                if not (0.45 <= float(vecs[ai] @ vecs[ni]) <= 0.88):
                    continue
                N.append(texts[ni])
            min_len = min(len(A), len(P), len(N))
            A, P, N = A[:min_len], P[:min_len], N[:min_len]

            hold = min(3000, min_len // 10)
            enc = fte.Encoder(model_path)
            base_acc = fte.triplet_accuracy(enc, A[:hold], P[:hold], N[:hold])
            print(f"baseline раунда: triplet-acc {base_acc:.4f}", flush=True)

            t0 = time.time()
            fte.train(enc, A[hold:], P[hold:], args.steps, args.batch, lr=1.5e-5)
            enc.model.eval()
            ft_acc = fte.triplet_accuracy(enc, A[:hold], P[:hold], N[:hold])
            print(f"finetuned: {ft_acc:.4f} (baseline {base_acc:.4f}), "
                  f"обучение {(time.time()-t0)/60:.0f} мин", flush=True)

            adopted = ft_acc > base_acc + 0.005
            version = len(json.loads((MODEL_DIR / 'embeddings_registry.json').read_text())["runs"]) + 1
            out_dir = MODEL_DIR / f"bge-small-ft-v{version}"
            if adopted:
                out_dir.mkdir(exist_ok=True)
                enc.model.save_pretrained(out_dir)
                enc.tok.save_pretrained(out_dir)
                print(f"ПРИНЯТО -> {out_dir}", flush=True)
            else:
                print("ОТКЛОНЕНО (нет улучшения)", flush=True)

            reg_path = MODEL_DIR / "embeddings_registry.json"
            reg = json.loads(reg_path.read_text())
            reg["runs"].append({
                "trained_at": utcnow(), "round": rnd, "pairs": int(min_len),
                "pairs_branch_b_cve": len(cA), "steps": args.steps,
                "base_model": str(model_path), "baseline_acc": round(base_acc, 4),
                "ft_acc": round(ft_acc, 4), "adopted": bool(adopted),
                "path": str(out_dir) if adopted else None,
            })
            reg_path.write_text(json.dumps(reg, indent=2, ensure_ascii=False))
            history.append((rnd, base_acc, ft_acc, adopted))

            if not adopted:
                print("Ранний стоп: улучшения нет", flush=True)
                break

            # пере-векторизация + пересборка структуры для следующего раунда
            rows = conn.execute(
                """SELECT id, title, body FROM items
                   WHERE is_duplicate = 0 AND passed_prefilter = 1""").fetchall()
            rids = [r["id"] for r in rows]
            rtexts = [((r["title"] or "") + "\n\n" + (r["body"] or ""))[:1200] for r in rows]
            print(f"Пере-эмбеддинг {len(rids)} items...", flush=True)
            t0 = time.time()
            for s in range(0, len(rids), 256):
                emb = enc.encode(rtexts[s:s + 256], batch=64, grad=False)
                conn.executemany(
                    "UPDATE items SET vector = ? WHERE id = ?",
                    [(e.astype(np.float16).tobytes(), i) for i, e in zip(rids[s:s + 256], emb)])
                conn.commit()
                if s % 10240 == 0:
                    print(f"  {s + 256}/{len(rids)} ({(s + 256) / max(time.time() - t0, 1):.0f}/с)",
                          flush=True)
            run("dedup_semantic.py")
            run("run_novelty.py")
            run("graph_clusters.py", "--min-sim", 0.55, "--resolution", 2.0)

        print("\n=== ИТОГИ МАРАФОНА ===")
        for rnd, b, f, ad in history:
            print(f"  раунд {rnd}: {b:.4f} -> {f:.4f} {'ПРИНЯТ' if ad else 'отклонён'}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
