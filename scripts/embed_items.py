#!/usr/bin/env python3
"""Эмбеддинг корпуса: bge-small-en-v1.5 через fastembed (ONNX, CPU), float16 в SQLite (ТЗ 3.4).

Идемпотентен: обрабатывает только items с vector IS NULL и is_duplicate=0.
Возобновляем: коммит пакетами. Прогон повторяется после бэкфиллов для новых items.
"""

import argparse
import time

import numpy as np

from common import ROOT  # noqa: F401

from zophiel import config
from zophiel.collector.base import utcnow
from zophiel.db import connect, init_db

MODEL = "BAAI/bge-small-en-v1.5"
BATCH = 256
MAX_TEXT = 1200  # title + body до этой длины (bge-small и так режет по 512 токенов)


def make_encoder(threads: int):
    """fastembed (база) либо дообученная модель из models/embeddings_registry.json
    (если последняя принята по holdout — ТЗ 10.3). Возвращает callable(texts)->np.float32."""
    import numpy as np

    reg = ROOT / "models" / "embeddings_registry.json"
    if reg.exists():
        import json

        runs = json.loads(reg.read_text()).get("runs", [])
        adopted = [r for r in runs if r.get("adopted") and r.get("path")]
        if adopted:
            path = adopted[-1]["path"]
            print(f"Энкодер: дообученная модель {path}")

            class _Enc:
                def __init__(self):
                    from transformers import AutoModel, AutoTokenizer

                    self.tok = AutoTokenizer.from_pretrained(path)
                    self.model = AutoModel.from_pretrained(path)
                    self.model.eval()

                def embed(self, texts, batch_size=64):
                    import torch

                    out = []
                    with torch.no_grad():
                        for s in range(0, len(texts), batch_size):
                            enc = self.tok(texts[s:s + batch_size], padding=True,
                                           truncation=True, max_length=512,
                                           return_tensors="pt")
                            cls = self.model(**enc).last_hidden_state[:, 0]
                            out.append(torch.nn.functional.normalize(cls, dim=-1).numpy())
                    return np.concatenate(out) if len(out) > 1 else out[0]

            return _Enc()
    from fastembed import TextEmbedding

    model = TextEmbedding(model_name=MODEL, threads=threads)

    def _fast(texts, batch_size=None):
        import numpy as np

        return [np.asarray(v, dtype=np.float32) for v in model.embed(texts, batch_size=batch_size or BATCH)]

    print(f"Энкодер: базовая {MODEL}")
    return _fast


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="максимум items (для тестов)")
    ap.add_argument("--threads", type=int, default=6)
    args = ap.parse_args()

    init_db()  # применяет миграции (graph_runs и пр.) к существующей БД
    conn = connect()
    try:
        encoder = make_encoder(args.threads)

        q = "SELECT id, title, body FROM items WHERE vector IS NULL AND is_duplicate = 0 ORDER BY id"
        if args.limit:
            q += f" LIMIT {args.limit}"
        rows = conn.execute(q).fetchall()
        total = len(rows)
        print(f"К эмбеддингу: {total} items, batch={BATCH}, threads={args.threads}")

        started = utcnow()
        t0 = time.time()
        done = 0
        for i in range(0, total, BATCH):
            chunk = rows[i:i + BATCH]
            texts = [(r["title"] or "") + "\n\n" + (r["body"] or "") for r in chunk]
            texts = [t[:MAX_TEXT] for t in texts]
            vecs = [np.asarray(v, dtype=np.float32) for v in encoder.embed(texts, batch_size=BATCH)]
            # L2-нормализация явно (ТЗ 3.4.4): float16-округление чуть денормализует
            norms = np.linalg.norm(vecs, axis=1, keepdims=True)
            norms[norms == 0] = 1.0
            vecs = vecs / norms
            conn.executemany(
                "UPDATE items SET vector = ? WHERE id = ?",
                [(v.astype(np.float16).tobytes(), r["id"]) for r, v in zip(chunk, vecs)],
            )
            conn.commit()
            done += len(chunk)
            if (i // BATCH) % 10 == 0 or done == total:
                rate = done / max(time.time() - t0, 0.001)
                print(f"  {done}/{total} ({rate:.0f} items/s)")

        conn.execute(
            """INSERT INTO run_metrics (run_id, stage, started_at, finished_at, items_seen, items_new, notes)
               VALUES (?, 'embed', ?, ?, ?, ?, ?)""",
            (started[:16], started, utcnow(), total, total, f"model={MODEL}, threads={args.threads}"),
        )
        conn.commit()
        print(f"OK: {total} векторов записано (float16, {time.time() - t0:.0f}с)")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
