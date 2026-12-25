"""Инференс классификатора + гейтинг «локально vs LLM» (ТЗ 10.1c).

Поддерживает два типа моделей из registry.json:
  - joblib (weak_cls, sklearn-API)
  - MLP v5: FP32 .pth (state_dict) и INT8 .ts (TorchScript, прод-артефакт)
Возвращает sklearn-совместимый адаптер, поэтому потребители не меняются.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import List, Optional, Tuple

import numpy as np

REGISTRY = Path(__file__).resolve().parents[1] / "models" / "registry.json"


class TorchMLPAdapter:
    """Sklearn-совместимая обёртка над Torch-моделью (FP32 или INT8)."""

    def __init__(self, model, classes):
        self.model = model
        self.classes_ = np.array(classes)

    def predict_proba(self, X: np.ndarray) -> np.ndarray:
        import torch

        was_training = getattr(self.model, "training", False)
        self.model.eval()
        with torch.no_grad():
            t = torch.tensor(np.ascontiguousarray(X, dtype=np.float32))
            proba = torch.softmax(self.model(t), dim=1).numpy()
        if was_training:
            self.model.train()
        return proba


def load_classifier():
    reg = json.loads(REGISTRY.read_text())
    accepted = [m for m in reg["models"] if m.get("status") == "accepted"]
    pool = accepted or reg["models"]
    # потребители классифицируют фид-айтемы: приоритет scope=feed
    feed = [m for m in pool if m.get("scope") in ("feed", "feed_with_unk")]
    # v9 с UNK-классом приоритетнее v7 (обучен на non-CVE домене)
    with_unk = [m for m in feed if m.get("scope") == "feed_with_unk"]
    if with_unk:
        feed = with_unk
    best = max(feed or pool,
               key=lambda m: m.get("val_f1", m.get("gold_f1", 0.0)))
    mtype = str(best.get("type", ""))
    # Прод-политика: если у лучшей MLP есть INT8-вариант в допуске (drop<=0.005),
    # сервим его — тот же класс качества, 4x меньше и быстрее на CPU.
    _has_feed_scope = bool(best.get("scope"))
    if "mlp" in mtype and not _has_feed_scope             and not str(best.get("type", "")).endswith("int8"):
        int8 = [m for m in pool
                if str(m.get("type", "")).endswith("int8")
                and m.get("f1_drop", 1.0) <= 0.005
                and str(m.get("path", "")).endswith(".ts")]
        if int8:
            best = max(int8, key=lambda m: m.get("val_f1_int8", 0.0))
            mtype = str(best.get("type", ""))

    if "mlp" in mtype:
        import torch

        path = best["path"]
        classes = best.get("classes") or ["infrastructure", "technical_boundary", "trust_boundary"]
        import sys as _sys
        for _p in ("/opt/zophiel/scripts",):
            if _p not in _sys.path:
                _sys.path.insert(0, _p)
        from mlp_v4_final_mac import BigMLP
        ck = torch.load(path, map_location="cpu", weights_only=False)
        sd = ck["state_dict"] if "state_dict" in ck else ck
        head_in = sd["head.weight"].shape[1]
        hidden = head_in * 2
        n_out = sd["head.weight"].shape[0]
        classes = ck.get("classes") or ["infrastructure", "technical_boundary", "trust_boundary"][:n_out]
        model = BigMLP(input_dim=384, hidden=hidden, n_classes=n_out, dropout=0.2)
        model.load_state_dict(sd)
        model.eval()
        return TorchMLPAdapter(model, classes), best

        if path.endswith(".ts"):
            model = torch.jit.load(path, map_location="cpu")
            model.eval()
        else:
            import sys as _sys

            for p in ("/opt/zophiel", "/opt/zophiel/scripts"):
                if p not in _sys.path:
                    _sys.path.insert(0, p)
            from mlp_v4_final_mac import BigMLP

            ck = torch.load(path, map_location="cpu", weights_only=False)
            sd = ck["state_dict"]
            # размерность выводим из чекпоинта (head: hidden//2 -> n_classes)
            head_in = sd["head.weight"].shape[1]
            hidden = head_in * 2
            model = BigMLP(input_dim=384, hidden=hidden,
                           n_classes=sd["head.weight"].shape[0], dropout=0.2)
            model.load_state_dict(sd)
            model.eval()
        return TorchMLPAdapter(model, classes), best

    import joblib

    model = joblib.load(best["path"])
    return model, best


# Ревью 10.10 (п.1): на non-CVE кривая coverage-risk ИНВЕРТИРОВАНА
# (acc 0.52@conf>=0.5 -> 0.30@conf>=0.85; conf<0.5 -> acc 0.714).
# Модель 1 на non-CVE НЕ ПРИНИМАЕТ авто-решений вовсе. Авто — только R-CVE
# (объективная CWE-метка). non-CVE -> low_confidence аннотация.
NONCVE_AUTO_ALLOWED = False
CP_A2_CONF_THRESHOLD = 0.66  # CVE-items: acc 0.761 @ coverage 0.56 (E1 v1; см. registry)


def predict_batch(model, vectors: np.ndarray) -> Tuple[List[str], np.ndarray]:
    proba = model.predict_proba(vectors)
    idx = np.argmax(proba, axis=1)
    conf = proba[np.arange(len(idx)), idx]
    labels = [model.classes_[i] for i in idx]
    return labels, conf


def predict_batch_abstaining(model, vectors: np.ndarray):
    """(labels, conf, abstain) — abstain=True: метка ниже CP_A2_CONF_THRESHOLD,
    потребителю разрешён только top-2 low-confidence, не авто-решение."""
    labels, conf = predict_batch(model, vectors)
    abstain = [bool(c < CP_A2_CONF_THRESHOLD) for c in conf]
    return labels, conf, abstain


def gate(conf: float, novelty_percentile: float, conf_threshold: float = 0.75) -> str:
    """Решение по одному item: 'local' | 'llm_queue'.

    Локально: уверенная классификация И невысокая новизна (это «однозначный повторяющийся
    случай» из ТЗ 10.1c). Всё новое/неуверенное — кандидат к LLM."""
    if conf >= conf_threshold and novelty_percentile < 0.95:
        return "local"
    return "llm_queue"
