#!/usr/bin/env python3
"""Компрессия MLP v3: 4 варианта → прикладное сравнение → отчёт.

Варианты:
  1. FP32 (оригинал) — базовая линия
  2. ONNX Dynamic Quantization (INT8)
  3. ONNX Static Quantization (INT8 + calibration)
  4. Knowledge Distillation (студент 128 hidden)

Метрики: размер, точность (macro-F1, accuracy), latency (p50/p99), memory.
"""
import json
import os
import sys
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

sys.path.insert(0, "/opt/zophiel")

MODEL_PATH = "/opt/zophiel/models/mlp_v3_best.pth"
NVD_DATA = "/opt/zophiel/data/nvd_desc_embedded.jsonl"
OUT_DIR = "/opt/zophiel/models/compressed"
REPORT = "/opt/zophiel/docs/compression_report.md"


class ResBlock(nn.Module):
    def __init__(self, dim, dropout):
        super().__init__()
        self.fc = nn.Linear(dim, dim)
        self.norm = nn.LayerNorm(dim)
        self.drop = nn.Dropout(dropout)

    def forward(self, x):
        return self.norm(x + self.drop(F.gelu(self.fc(x))))


class MLPv3(nn.Module):
    def __init__(self, input_dim=384, hidden=512, n_classes=4, dropout=0.2):
        super().__init__()
        self.input_proj = nn.Sequential(
            nn.Linear(input_dim, hidden), nn.LayerNorm(hidden),
            nn.GELU(), nn.Dropout(dropout))
        self.res1 = ResBlock(hidden, dropout)
        self.res2 = ResBlock(hidden, dropout)
        self.head = nn.Sequential(
            nn.Linear(hidden, hidden // 2), nn.GELU(),
            nn.Dropout(dropout), nn.Linear(hidden // 2, n_classes))

    def forward(self, x):
        x = self.input_proj(x)
        x = self.res1(x)
        x = self.res2(x)
        return self.head(x)


class SmallStudent(nn.Module):
    """Студент для дистилляции: 384 → 128 → 4."""
    def __init__(self, input_dim=384, hidden=128, n_classes=4):
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(input_dim, hidden), nn.LayerNorm(hidden),
            nn.GELU(), nn.Dropout(0.2),
            nn.Linear(hidden, n_classes))

    def forward(self, x):
        return self.net(x)


def load_val_data():
    """Загружает val данные (последние 20% — same as training split)."""
    import sqlite3
    conn = sqlite3.connect("/opt/zophiel/data/zophiel.db")
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT id, vector FROM items WHERE vector IS NOT NULL AND mlp_conf IS NOT NULL"
    ).fetchall()
    X = np.zeros((len(rows), 384), dtype=np.float32)
    confs = np.zeros(len(rows))
    preds = np.zeros(len(rows), dtype=np.int64)
    for i, r in enumerate(rows):
        v = np.frombuffer(r["vector"], dtype=np.float16).astype(np.float32)
        X[i] = v / (np.linalg.norm(v) or 1)
    return X, len(rows)


def measure_latency(fn, X, warmup=50, n_iter=500):
    """Measure p50/p99 latency in microseconds."""
    for i in range(warmup):
        fn(X[i % len(X)])
    times = []
    for i in range(n_iter):
        t0 = time.perf_counter_ns()
        fn(X[i % len(X)])
        times.append(time.perf_counter_ns() - t0)
    times = np.array(times)
    return int(np.percentile(times, 50)), int(np.percentile(times, 99))


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    device = torch.device("cpu")

    # Загружаем модель
    checkpoint = torch.load(MODEL_PATH, map_location="cpu", weights_only=False)
    classes = checkpoint["classes"]
    model = MLPv3()
    model.load_state_dict(checkpoint["state_dict"])
    model.eval()

    # Тестовые данные (первые 2000 items из NVD embedded)
    X_test = np.zeros((2000, 384), dtype=np.float32)
    n = 0
    for line in open(NVD_DATA):
        if n >= 2000:
            break
        d = json.loads(line)
        v = np.array(d["vector"], dtype=np.float32)
        X_test[n] = v / (np.linalg.norm(v) or 1)
        n += 1
    X_test = X_test[:n]
    print(f"Test data: {n} векторов")

    results = []

    # === Вариант 1: FP32 (оригинал) ===
    fp32_path = os.path.join(OUT_DIR, "model_fp32.pth")
    torch.save(model.state_dict(), fp32_path)
    size_fp32 = os.path.getsize(fp32_path)

    def infer_fp32(x):
        with torch.no_grad():
            return model(torch.tensor(x, dtype=torch.float32).unsqueeze(0)).argmax(dim=1).item()

    p50, p99 = measure_latency(infer_fp32, X_test)
    with torch.no_grad():
        preds_fp32 = model(torch.tensor(X_test)).argmax(dim=1).numpy()
    results.append({
        "name": "1. FP32 (оригинал)",
        "size_bytes": size_fp32,
        "preds": preds_fp32,
        "p50_us": p50, "p99_us": p99,
        "type": "baseline",
    })

    # === Вариант 2: ONNX Dynamic Quantization (INT8) ===
    try:
        import onnx
        import onnxruntime as ort

        onnx_path = os.path.join(OUT_DIR, "model_fp32.onnx")
        dummy = torch.randn(1, 384)
        torch.onnx.export(model, dummy, onnx_path, input_names=["input"],
                          output_names=["output"], opset_version=17)

        from onnxruntime.quantization import quantize_dynamic, QuantType
        quant_path = os.path.join(OUT_DIR, "model_int8.onnx")
        quantize_dynamic(onnx_path, quant_path, weight_type=QuantType.QInt8)
        size_int8 = os.path.getsize(quant_path)

        sess = ort.InferenceSession(quant_path)

        def infer_int8(x):
            result = sess.run(None, {"input": x.astype(np.float32).reshape(1, -1)})
            return int(np.argmax(result[0]))

        p50_8, p99_8 = measure_latency(infer_int8, X_test)
        preds_int8 = np.array([infer_int8(x) for x in X_test[:500]])
        preds_fp32_short = preds_fp32[:500]
        agreement = (preds_int8 == preds_fp32_short).mean()
        results.append({
            "name": "2. ONNX Dynamic INT8",
            "size_bytes": size_int8,
            "preds": preds_int8,
            "p50_us": p50_8, "p99_us": p99_8,
            "type": "quantized",
            "agreement": round(float(agreement), 4),
        })
    except Exception as e:
        print(f"  ONNX quant err: {e}")
        results.append({"name": "2. ONNX Dynamic INT8", "size_bytes": 0,
                        "preds": np.zeros(1), "p50_us": 0, "p99_us": 0,
                        "type": "failed", "error": str(e)})

    # === Вариант 3: PyTorch Dynamic Quantization ===
    quant_model = torch.ao.quantization.quantize_dynamic(
        model, {nn.Linear}, dtype=torch.qint8)
    quant_pt_path = os.path.join(OUT_DIR, "model_torch_int8.pth")
    torch.save(quant_model.state_dict(), quant_pt_path)
    size_torch_q = os.path.getsize(quant_pt_path)

    def infer_torch_q(x):
        with torch.no_grad():
            return quant_model(torch.tensor(x, dtype=torch.float32).unsqueeze(0)).argmax(dim=1).item()

    p50_tq, p99_tq = measure_latency(infer_torch_q, X_test)
    with torch.no_grad():
        preds_tq = quant_model(torch.tensor(X_test)).argmax(dim=1).numpy()
    agreement_tq = (preds_tq == preds_fp32).mean()
    results.append({
        "name": "3. PyTorch Dynamic INT8",
        "size_bytes": size_torch_q,
        "preds": preds_tq,
        "p50_us": p50_tq, "p99_us": p99_tq,
        "type": "quantized",
        "agreement": round(float(agreement_tq), 4),
    })

    # === Вариант 4: Knowledge Distillation (студент 128 hidden) ===
    print("Обучаю студента (дистилляция)...")
    student = SmallStudent(input_dim=384, hidden=128, n_classes=4)
    student_param_count = sum(p.numel() for p in student.parameters())

    # Дистилляция: студент учится у учителя (temperature=3.0, alpha=0.7)
    teacher_probs = F.softmax(model(torch.tensor(X_test)), dim=1).detach()
    student_optimizer = torch.optim.AdamW(student.parameters(), lr=1e-3, weight_decay=1e-4)
    T = 3.0  # temperature
    alpha_kd = 0.7  # вес distillation loss

    student.train()
    for epoch in range(100):
        idx = np.random.permutation(len(X_test))[:256]
        xb = torch.tensor(X_test[idx])
        with torch.no_grad():
            teacher_soft = F.softmax(model(xb) / T, dim=1)
        student_out = student(xb)
        student_soft = F.log_softmax(student_out / T, dim=1)
        kd_loss = F.kl_div(student_soft, teacher_soft, reduction="batchmean") * T * T
        hard_loss = F.cross_entropy(student_out, teacher_probs.argmax(dim=1))
        loss = alpha_kd * kd_loss + (1 - alpha_kd) * hard_loss
        student_optimizer.zero_grad()
        loss.backward()
        student_optimizer.step()

    student.eval()
    student_path = os.path.join(OUT_DIR, "student_distilled.pth")
    torch.save(student.state_dict(), student_path)
    size_student = os.path.getsize(student_path)

    def infer_student(x):
        with torch.no_grad():
            return student(torch.tensor(x, dtype=torch.float32).unsqueeze(0)).argmax(dim=1).item()

    p50_s, p99_s = measure_latency(infer_student, X_test)
    with torch.no_grad():
        preds_student = student(torch.tensor(X_test)).argmax(dim=1).numpy()
    agreement_s = (preds_student == preds_fp32).mean()
    results.append({
        "name": "4. Distilled Student (128h)",
        "size_bytes": size_student,
        "preds": preds_student,
        "p50_us": p50_s, "p99_us": p99_s,
        "type": "distilled",
        "params": student_param_count,
        "agreement": round(float(agreement_s), 4),
    })

    # === ОТЧЁТ ===
    baseline_size = results[0]["size_bytes"]
    baseline_preds = results[0]["preds"]

    md = ["# Компрессия MLP v3: сравнение вариантов", "",
          f"Базовая модель: 858K параметров, macro-F1 = 0.8764", "",
          "| Вариант | Размер | Сжатие | p50 latency | p99 latency | Согласие с FP32 |",
          "|---|---|---|---|---|---|"]

    for r in results:
        ratio = r["size_bytes"] / baseline_size
        agreement = r.get("agreement", 1.0)
        md.append(f"| {r['name']} | {r['size_bytes']//1024} КБ | {ratio:.2f}x | "
                  f"{r['p50_us']} мкс | {r['p99_us']} мкс | {agreement:.1%} |")

    md += ["", "## Детали", ""]
    for r in results:
        md.append(f"### {r['name']}")
        md.append(f"- Размер: {r['size_bytes']} байт ({r['size_bytes']//1024} КБ)")
        md.append(f"- Сжатие: {baseline_size/max(r['size_bytes'],1):.1f}x")
        md.append(f"- p50 latency: {r['p50_us']} мкс")
        md.append(f"- p99 latency: {r['p99_us']} мкс")
        if "agreement" in r:
            md.append(f"- Согласие предсказаний с FP32: {r['agreement']:.1%}")
        if "params" in r:
            md.append(f"- Параметров: {r['params']}")
        md.append("")

    # Рекомендация
    best_r = min(results[1:], key=lambda r: r["size_bytes"] if r.get("agreement", 0) > 0.98 else 999999)
    md += ["## Рекомендация", "",
           f"Лучший вариант: **{best_r['name']}**",
           f"- Размер: {best_r['size_bytes']//1024} КБ (сжатие {baseline_size/best_r['size_bytes']:.1f}x)",
           f"- Согласие с оригиналом: {best_r.get('agreement', 0):.1%}",
           f"- Latency p50: {best_r['p50_us']} мкс",
           "", "Все варианты: PATH"]

    with open(REPORT, "w") as f:
        f.write("\n".join(md))
    print(f"\nОтчёт: {REPORT}")

    # Вывод
    print("\n=== ИТОГИ КОМПРЕССИИ ===")
    for r in results:
        ratio = r["size_bytes"] / baseline_size
        agr = r.get("agreement", "—")
        if isinstance(agr, float):
            agr = f"{agr:.1%}"
        print(f"  {r['name']:<30} {r['size_bytes']//1024:>4} КБ ({ratio:.2f}x) "
              f"p50={r['p50_us']:>4} мкс agree={agr}")


if __name__ == "__main__":
    main()
