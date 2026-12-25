#!/usr/bin/env python3
"""Обучение локального классификатора attack_class (ТЗ 10.1c, до-LLM версия).

Источник меток (приоритет):
  1. llm_analysis (этап 3, когда появятся >= 500 меток GLM) — эталон;
  2. слабая разметка weak_labels (regex по таксономии Приложения А) — только однозначные.

Модель: LogisticRegression на замороженных эмбеддингах bge-small (384d).
Разделение: временное (train < cutoff, val >= cutoff) — без утечки из будущего.
Артефакт: models/weak_cls_vN.joblib + запись в models/registry.json (ТЗ 10.3).

  python scripts/train_classifier.py --val-since 2026-07-01
"""

import argparse
import json
import time
from pathlib import Path

import numpy as np

from common import ROOT  # noqa: F401

from zophiel import config
from zophiel.weak_labels import weak_label

MODELS_DIR = ROOT / "models"


def build_dataset(conn, use_llm_labels=False):
    rows = conn.execute(
        """SELECT i.id, i.title, i.body, i.vector, i.published_at,
               (SELECT la.attack_class FROM llm_analysis la WHERE la.item_id = i.id) AS llm_class
           FROM items i
           WHERE i.vector IS NOT NULL AND i.is_duplicate = 0
             AND i.passed_prefilter = 1 AND i.published_at IS NOT NULL"""
    ).fetchall()
    ids, texts, labels, dates, vectors = [], [], [], [], []
    n_llm = 0
    for r in rows:
        text = (r["title"] or "") + "\n" + (r["body"] or "")[:1500]
        label = None
        if use_llm_labels and r["llm_class"]:
            label = r["llm_class"]
            n_llm += 1
        else:
            label = weak_label(text)
        if label is None:
            continue
        ids.append(r["id"])
        labels.append(label)
        dates.append(r["published_at"][:10])
        v = np.frombuffer(r["vector"], dtype=np.float16).astype(np.float32)
        n = np.linalg.norm(v)
        vectors.append(v / n if n > 0 else v)
    return ids, labels, dates, np.vstack(vectors), n_llm


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--val-since", default="2026-07-01")
    ap.add_argument("--min-conf", type=float, default=0.75,
                    help="порог confident-доли: сколько % val закрывается локально")
    args = ap.parse_args()

    from sklearn.linear_model import LogisticRegression
    from sklearn.calibration import CalibratedClassifierCV
    from sklearn.metrics import classification_report, f1_score

    import sqlite3

    conn = sqlite3.connect(config.db_path(), timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        n_llm_rows = conn.execute(
            "SELECT COUNT(*) FROM llm_analysis WHERE attack_class IS NOT NULL").fetchone()[0]
        use_llm = n_llm_rows >= 500
        print(f"Метки: {'GLM (эталон)' if use_llm else 'слабая разметка (regex)'}; "
              f"llm_analysis строк: {n_llm_rows}")

        t0 = time.time()
        ids, labels, dates, X, n_llm = build_dataset(conn, use_llm)
        print(f"Датасет: {len(ids)} items, {len(set(labels))} классов ({time.time()-t0:.0f}с)")
        from collections import Counter

        for cls, n in Counter(labels).most_common():
            print(f"  {cls:<22} {n}")

        train_mask = np.array([d < args.val_since for d in dates])
        val_mask = ~train_mask
        if train_mask.sum() < 500 or val_mask.sum() < 100:
            print("Мало данных для временного сплита")
            return 1

        y_train = np.array(labels)[train_mask]
        y_val = np.array(labels)[val_mask]

        # --- выбор модели: LR vs калиброванная LR (точность вероятностей = качество гейтинга)
        candidates = {
            "logreg": LogisticRegression(max_iter=3000, C=4.0, class_weight="balanced",
                                         n_jobs=-1),
            "logreg+calib(sigmoid)": CalibratedClassifierCV(
                LogisticRegression(max_iter=3000, C=4.0, class_weight="balanced", n_jobs=-1),
                method="sigmoid", cv=3),
        }
        best_name, best_clf, best_f1 = None, None, -1.0
        for name, clf in candidates.items():
            clf.fit(X[train_mask], y_train)
            f1 = f1_score(y_val, clf.predict(X[val_mask]), average="macro")
            print(f"  кандидат {name}: val macro-F1 = {f1:.3f}")
            if f1 > best_f1:
                best_name, best_clf, best_f1 = name, clf, f1
        clf = best_clf
        print(f"Выбрана модель: {best_name}")

        val_true = y_val
        val_pred = clf.predict(X[val_mask])
        val_proba = clf.predict_proba(X[val_mask])
        val_conf = val_proba.max(axis=1)
        macro_f1 = f1_score(val_true, val_pred, average="macro")
        print(f"\nVal ({val_mask.sum()} items, >= {args.val_since}): macro-F1 = {macro_f1:.3f}")
        print(classification_report(val_true, val_pred, zero_division=0))

        # --- оптимизация порога уверенности: максимизируем покрытие при acc >= 0.95
        print("Порог уверенности (гейтинг local/llm):")
        best_thr, best_cov = args.min_conf, 0.0
        for thr in (0.70, 0.75, 0.80, 0.85, 0.90):
            m = val_conf >= thr
            acc = (val_pred[m] == val_true[m]).mean() if m.any() else 0
            cov = m.mean()
            print(f"  thr={thr:.2f}: покрытие {cov:.0%}, точность {acc:.3f}")
            if acc >= 0.95 and cov > best_cov:
                best_thr, best_cov = thr, cov
        conf_mask = val_conf >= best_thr
        acc_at_conf = (val_pred[conf_mask] == val_true[conf_mask]).mean() if conf_mask.any() else 0
        print(f"Выбран порог {best_thr:.2f}: {conf_mask.mean():.0%} val-items закрывается "
              f"локально с точностью {acc_at_conf:.2f}")

        # model registry (ТЗ 10.3)
        MODELS_DIR.mkdir(exist_ok=True)
        reg_path = MODELS_DIR / "registry.json"
        reg = json.loads(reg_path.read_text()) if reg_path.exists() else {"models": []}
        version = 1 + max([m["version"] for m in reg["models"]], default=0)
        path = MODELS_DIR / f"weak_cls_v{version}.joblib"
        import joblib

        joblib.dump(clf, path)
        reg["models"].append({
            "version": version,
            "path": str(path),
            "trained_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "labels_source": "llm" if use_llm else "weak_regex",
            "model": best_name,
            "train_n": int(train_mask.sum()),
            "val_n": int(val_mask.sum()),
            "val_since": args.val_since,
            "val_f1": round(float(macro_f1), 4),
            "conf_threshold": float(best_thr),
            "confident_share": round(float(conf_mask.mean()), 3),
            "confident_accuracy": round(float(acc_at_conf), 4),
        })
        reg_path.write_text(json.dumps(reg, indent=2, ensure_ascii=False))
        print(f"\nМодель сохранена: {path.name} (v{version}), registry.json обновлён")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
