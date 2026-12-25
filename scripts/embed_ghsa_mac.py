#!/usr/bin/env python3
"""Эмбеддинг GHSA advisories на Mac (ft-модель bge-small-ft-v1 через fastembed).
Выход: data/ml/ghsa_embedded.jsonl (ghsa_id, cves, severity, collapsed_class?, vector)."""
import json
import sys
import time
from pathlib import Path

import numpy as np
import torch
from transformers import AutoModel, AutoTokenizer

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "data/ml/ghsa_for_embedding.jsonl"
OUT = ROOT / "data/ml/ghsa_embedded.jsonl"
MODEL_DIR = ROOT / "models/bge-small-ft-v1"


def main():
    items = []
    for line in open(SRC):
        try:
            d = json.loads(line)
        except Exception:
            continue
        if not isinstance(d, dict):
            continue
        text = (d.get("text") or "").strip()
        if len(text) < 20:
            continue
        items.append(d)
    print(f"Валидных advisories: {len(items)}", flush=True)

    device = torch.device("mps" if torch.backends.mps.is_available() else "cpu")
    print(f"Device: {device}", flush=True)
    tok = AutoTokenizer.from_pretrained(str(MODEL_DIR))
    model = AutoModel.from_pretrained(str(MODEL_DIR)).to(device).eval()

    texts = [d["text"][:2000] for d in items]
    t0 = time.time()
    vecs = []
    BS = 128
    with torch.no_grad():
        for s in range(0, len(texts), BS):
            enc = tok(texts[s:s + BS], padding=True, truncation=True,
                      max_length=256, return_tensors="pt").to(device)
            cls = model(**enc).last_hidden_state[:, 0]
            v = torch.nn.functional.normalize(cls, dim=-1).cpu().numpy()
            vecs.append(v)
            if (s // BS) % 10 == 0:
                print(f"  {s + BS}/{len(texts)} [{time.time()-t0:.0f}с]", flush=True)
    vecs = np.concatenate(vecs)
    print(f"Встроено {len(vecs)} за {time.time()-t0:.0f}с", flush=True)

    n = 0
    with open(OUT, "w") as f:
        for d, v in zip(items, vecs):
            rec = {
                "ghsa_id": d.get("ghsa_id"),
                "cves": d.get("cves") or [],
                "severity": d.get("severity"),
                "collapsed_class": d.get("collapsed_class", ""),
                "vector": [round(float(x), 6) for x in v],
            }
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            n += 1
    print(f"Сохранено: {OUT} ({n} строк)", flush=True)


if __name__ == "__main__":
    main()
