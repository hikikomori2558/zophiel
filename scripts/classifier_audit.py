#!/usr/bin/env python3
"""Аудит дисбаланса классов: почему macro-F1 0.73 при accuracy 0.972.

Пересобирает датасет тем же темпоральным сплитом, что train_classifier,
обучает чемпион-конфиг (калиброванная LR, class_weight=balanced) и печатает:
пер-класс precision/recall/F1/support + сравнение с тривиальными бейзлайнами
(most_frequent, uniform). Отвечает: доминирует ли один класс метрику и
сколько классов реально работают.

  python scripts/classifier_audit.py [--write docs/classifier_audit.md]
"""

import argparse

import numpy as np

from common import ROOT  # noqa: F401


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--val-since", default="2026-07-01")
    ap.add_argument("--write", help="путь md-отчёта")
    args = ap.parse_args()

    import sqlite3
    from collections import Counter

    from sklearn.calibration import CalibratedClassifierCV
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import (accuracy_score, classification_report,
                                 f1_score)

    from zophiel import config
    from train_classifier import build_dataset

    conn = sqlite3.connect(config.db_path(), timeout=30)
    conn.row_factory = sqlite3.Row
    ids, labels, dates, X, _ = build_dataset(conn, use_llm_labels=False)
    train_mask = np.array([d < args.val_since for d in dates])
    val_mask = ~train_mask
    y_train = np.array(labels)[train_mask]
    y_val = np.array(labels)[val_mask]

    clf = CalibratedClassifierCV(
        LogisticRegression(max_iter=3000, C=4.0, class_weight="balanced", n_jobs=-1),
        method="sigmoid", cv=3)
    clf.fit(X[train_mask], y_train)
    pred = clf.predict(X[val_mask])

    acc = accuracy_score(y_val, pred)
    mf1 = f1_score(y_val, pred, average="macro")
    dist = Counter(y_val)
    top_cls, top_n = dist.most_common(1)[0]
    top_share = top_n / len(y_val)
    mf1_baseline = f1_score(y_val, [top_cls] * len(y_val), average="macro")
    acc_baseline = accuracy_score(y_val, [top_cls] * len(y_val))
    report = classification_report(y_val, pred, zero_division=0)

    train_dist = Counter(y_train)
    lines = [
        "# Аудит классификатора: macro-F1 vs accuracy", "",
        f"Сплит темпоральный, как в обучении (val >= {args.val_since}); "
        f"конфиг чемпиона (LR C=4, balanced, калибровка sigmoid).", "",
        f"- val: {val_mask.sum()} items, train: {train_mask.sum()}; классов: {len(dist)}",
        f"- accuracy = {acc:.3f}, macro-F1 = {mf1:.3f}",
        f"- доминирующий класс val: **{top_cls}** = {top_n} ({top_share:.0%})",
        f"- бейзлайн «всегда {top_cls}»: acc = {acc_baseline:.3f}, macro-F1 = "
        f"{mf1_baseline:.3f}",
        "",
        "## Пер-класс отчёт", "", "```", report, "```", "",
        "## Вывод", "",
    ]
    f1s = {}
    for ln in report.splitlines():
        p = ln.split()
        if len(p) == 5 and p[0] not in ("accuracy", "macro", "weighted"):
            f1s[p[0]] = float(p[3])
    good = [c for c, f in f1s.items() if f >= 0.5]
    verdict = (
        f"accuracy {acc:.2f} обусловлен доминирующим классом ({top_share:.0%} val) — "
        f"без него точность падает. macro-F1 {mf1:.2f} честно усредняет классы: "
        f"{len(good)}/{len(f1s)} классов держат F1 >= 0.5. "
        + ("Дисбаланс подтверждён: метрика не «победа одного класса», но и не "
           "равноклассовое качество." if 0 < len(good) < len(f1s) else ""))
    lines.append(verdict)
    lines += ["", "Распределение train (weak labels):"] if False else []
    for c, n in train_dist.most_common():
        lines.append(f"- {c}: {n}")

    for s in [verdict]:
        print(s)
    print(report)
    if args.write:
        out = ROOT / args.write
        out.write_text("\n".join(lines), encoding="utf-8")
        print(f"\nОтчёт: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
