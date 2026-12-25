#!/usr/bin/env python3
"""Ночной эксперимент N6: пер-классные пороги уверенности для слабых классов.

Гипотеза: protocol_confusion / parsing_differential / identity_auth страдают от
ложных попаданий извне (крупные классы затягивают границу). Повышенный порог
уверенности ТОЛЬКО для слабых классов уменьшит FP в них, не тронув покрытие
сильных.

Гейт приёмки (ночной закон, ТЗ 10.3): macro-F1 на holdout НЕ ПАДАЕТ,
покрытие (доля val с локальным классом) НЕ ПАДАЕТ больше чем на 2 п.п.
Иначе — отклонено, что и фиксируется.

  python scripts/class_exp_weak.py
"""

import numpy as np

from common import ROOT  # noqa: F401

WEAK = {"protocol_confusion", "parsing_differential", "identity_auth"}
GLOBAL_CONF = 0.75


def evaluate(y_true, y_pred, conf, floors):
    """macro-F1 и покрытие при пер-классных порогах; ниже порога -> отказ."""
    from sklearn.metrics import f1_score

    kept_true, kept_pred = [], []
    for t, p, c in zip(y_true, y_pred, conf):
        bar = floors.get(p, GLOBAL_CONF)
        if c >= bar:
            kept_true.append(t)
            kept_pred.append(p)
    cov = len(kept_true) / len(y_true)
    f1 = f1_score(kept_true, kept_pred, average="macro",
                  labels=sorted(set(y_true)), zero_division=0)
    return f1, cov


def main() -> int:
    import sqlite3

    from sklearn.calibration import CalibratedClassifierCV
    from sklearn.linear_model import LogisticRegression

    from zophiel import config
    from train_classifier import build_dataset

    conn = sqlite3.connect(config.db_path(), timeout=30)
    conn.row_factory = sqlite3.Row
    ids, labels, dates, X, _ = build_dataset(conn, use_llm_labels=False)
    train_mask = np.array([d < "2026-07-01" for d in dates])
    val_mask = ~train_mask
    y_true = np.array(labels)[val_mask]

    clf = CalibratedClassifierCV(
        LogisticRegression(max_iter=3000, C=4.0, class_weight="balanced", n_jobs=-1),
        method="sigmoid", cv=3)
    clf.fit(X[train_mask], np.array(labels)[train_mask])
    proba = clf.predict_proba(X[val_mask])
    idx = np.argmax(proba, axis=1)
    conf = proba[np.arange(len(idx)), idx]
    y_pred = np.array([clf.classes_[i] for i in idx])

    base_f1, base_cov = evaluate(y_true, y_pred, conf, {})
    print(f"бейзлайн (порог {GLOBAL_CONF}): macro-F1={base_f1:.3f} покрытие={base_cov:.1%}")

    best = None
    for bar in (0.80, 0.85, 0.90):
        floors = {c: bar for c in WEAK}
        f1, cov = evaluate(y_true, y_pred, conf, floors)
        verdict = "OK" if f1 >= base_f1 and cov >= base_cov - 0.02 else "отклонено"
        print(f"  пол {bar:.2f} для слабых: macro-F1={f1:.3f} покрытие={cov:.1%} -> {verdict}")
        if f1 >= base_f1 and cov >= base_cov - 0.02 and (best is None or f1 > best[1]):
            best = (bar, f1, cov)

    if best:
        bar, f1, cov = best
        print(f"\nПРИНЯТО: пер-классный порог {bar} для {sorted(WEAK)}: "
              f"macro-F1 {base_f1:.3f}->{f1:.3f}, покрытие {base_cov:.1%}->{cov:.1%}")
        print("Применение: записать в models/registry.json поле per_class_conf, "
              "классификатор не менять до утренней проверки владельцем.")
        import json

        reg = ROOT / "models" / "registry.json"
        d = json.loads(reg.read_text())
        d["per_class_conf_experiment"] = {
            "classes": sorted(WEAK), "conf": bar,
            "base_macro_f1": round(base_f1, 4), "new_macro_f1": round(f1, 4),
            "base_coverage": round(base_cov, 4), "new_coverage": round(cov, 4),
            "status": "adopted-pending-owner",
            "note": "применить в classify.py после утренней проверки",
        }
        reg.write_text(json.dumps(d, ensure_ascii=False, indent=2))
    else:
        print("\nОТКЛОНЕНО: ни один порог не прошёл гейт — слабые классы честно "
              "остаются слабыми до LLM-меток (нужен объём, не пороги).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
