#!/usr/bin/env python3
"""Сжатие MLP v5: PyTorch dynamic INT8-квантизация.
Ворота сжатия: деградация macro-F1 <= 0.005 от FP32-бейзлайна на том же val.
Выход: models/mlp_v5_int8.pth (для прод на debian CPU)."""
import json
import sys
import time
from pathlib import Path

import numpy as np
import torch
import torch.ao.quantization as quant
from sklearn.metrics import f1_score, accuracy_score

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from mlp_v4_final_mac import BigMLP, load_jsonl, DUMP, EXPERT, OUT, REGISTRY, MIN_CLASS_N

INT8_OUT = ROOT / "models/mlp_v5_int8.pth"
MAX_F1_DROP = 0.005


def main():
    torch.manual_seed(42)
    np.random.seed(42)

    ckpt = torch.load(OUT, map_location="cpu")
    classes = ckpt["classes"]
    n_classes = len(classes)
    print(f"Чекпоинт: {OUT.name}, классы={classes}, метрики={ckpt.get('metrics')}")

    # === Данные: тот же val, что при обучении (seed и split детерминированы) ===
    X_nvd, y_nvd_raw = load_jsonl(DUMP)
    X_exp, y_exp_raw = load_jsonl(EXPERT)
    X_all = np.concatenate([X_nvd, X_exp])
    y_all = y_nvd_raw + y_exp_raw
    cls_to_idx = {c: i for i, c in enumerate(classes)}
    y_idx = np.array([cls_to_idx.get(c, -1) for c in y_all])
    norms = np.linalg.norm(X_all, axis=1, keepdims=True)
    norms[norms == 0] = 1
    X = X_all / norms
    mask = y_idx >= 0
    X, y_idx = X[mask], y_idx[mask]

    perm = np.random.permutation(len(X))
    split = int(len(X) * 0.8)
    val_idx = perm[split:]
    X_v = torch.tensor(X[val_idx])
    y_v = y_idx[val_idx]
    print(f"Val: {len(val_idx)}")

    # === FP32 бейзлайн ===
    model_fp32 = BigMLP(input_dim=384, hidden=1536, n_classes=n_classes, dropout=0.2)
    model_fp32.load_state_dict(ckpt["state_dict"])
    model_fp32.eval()
    with torch.no_grad():
        pred_fp32 = model_fp32(X_v).argmax(dim=1).numpy()
    f1_fp32 = f1_score(y_v, pred_fp32, average="macro")
    acc_fp32 = accuracy_score(y_v, pred_fp32)
    print(f"FP32:  macro-F1={f1_fp32:.4f} acc={acc_fp32:.4f}")

    # === INT8 dynamic quantization (Linear-слои) ===
    # На Apple Silicon динамический INT8 требует явного qnnpack-движка
    engine = None
    for e in ("qnnpack", "onednn", "x86", "fbgemm"):
        try:
            torch.backends.quantized.engine = e
            engine = torch.backends.quantized.engine
            if engine == e:
                break
        except (RuntimeError, ValueError):
            continue
    print(f"Quant engine: {engine}")
    model_int8 = quant.quantize_dynamic(model_fp32, {torch.nn.Linear}, dtype=torch.qint8)
    model_int8.eval()
    with torch.no_grad():
        pred_int8 = model_int8(X_v).argmax(dim=1).numpy()
    f1_int8 = f1_score(y_v, pred_int8, average="macro")
    acc_int8 = accuracy_score(y_v, pred_int8)
    print(f"INT8:  macro-F1={f1_int8:.4f} acc={acc_int8:.4f}")

    drop = f1_fp32 - f1_int8
    gate = drop <= MAX_F1_DROP
    print(f"Деградация F1: {drop:.4f} (лимит {MAX_F1_DROP}) → "
          f"{'PASS' if gate else 'FAIL'}")

    # === Замер скорости ===
    X_bench = X_v[:2048]
    for name, m in (("FP32", model_fp32), ("INT8", model_int8)):
        with torch.no_grad():
            m(X_bench)  # прогрев
            t0 = time.time()
            for _ in range(20):
                m(X_bench)
            dt = (time.time() - t0) / 20
        print(f"  {name}: {dt*1000:.1f} мс/батч (2048)")

    # === Сохранение ===
    import io
    buf = io.BytesIO()
    torch.save(model_int8, buf)
    size_int8 = buf.tell()
    buf2 = io.BytesIO()
    torch.save(model_fp32, buf2)
    size_fp32 = buf2.tell()
    print(f"Размер: FP32={size_fp32/1e6:.1f}МБ → INT8={size_int8/1e6:.1f}МБ "
          f"({size_fp32/size_int8:.1f}x)")

    if gate:
        torch.save({"model": model_int8, "classes": classes,
                    "quantized": "dynamic_int8",
                    "metrics": {"macro_f1_fp32": round(f1_fp32, 4),
                                "macro_f1_int8": round(f1_int8, 4),
                                "accuracy_int8": round(acc_int8, 4)}},
                   INT8_OUT)
        print(f"Сохранено: {INT8_OUT}")

        try:
            reg = json.load(open(REGISTRY))
            reg["models"].append({
                "version": 5,
                "type": "mlp_v5_int8",
                "path": str(INT8_OUT),
                "quantization": "dynamic_int8",
                "val_f1_fp32": round(f1_fp32, 4),
                "val_f1_int8": round(f1_int8, 4),
                "f1_drop": round(drop, 4),
                "accuracy_int8": round(acc_int8, 4),
                "size_fp32_mb": round(size_fp32 / 1e6, 1),
                "size_int8_mb": round(size_int8 / 1e6, 1),
                "trained_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "status": "accepted" if gate else "rejected",
            })
            json.dump(reg, open(REGISTRY, "w"), indent=1)
            print("Registry обновлён")
        except Exception as e:
            print(f"registry err: {e}")
    else:
        print("Ворота не пройдены — INT8 не сохранён. Попробовать QAT или FP16.")


if __name__ == "__main__":
    main()
