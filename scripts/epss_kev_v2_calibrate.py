#!/usr/bin/env python3
"""Калибровка модели 2a v2: изотоника + операционные пороги по целевой точности.
Читает победителя из registry, считает скоры на val-когортах (из пикла),
подбирает пороги под precision {0.5, 0.7, 0.9}, сохраняет thresholds.json.
"""
import json
import sys
import time

import joblib
import numpy as np
import pandas as pd

sys.path.insert(0, "/opt/zophiel")
from epss_kev_v2_train import FEATS

OUT_DIR = "/opt/zophiel/models"
REGISTRY = f"{OUT_DIR}/registry.json"
PICKLE = "/opt/zophiel/data/epss_kev_v2_cohorts.pkl"
THRESH_OUT = f"{OUT_DIR}/epss_kev_v2_thresholds.json"
TARGETS = (0.5, 0.7, 0.9)


def load_winner(entry):
    name = entry["winner"]
    if name == "hist_gbm":
        return joblib.load(f"{OUT_DIR}/epss_kev_v2_hgb.joblib"), "sklearn"
    if name == "logreg":
        return joblib.load(f"{OUT_DIR}/epss_kev_v2_logreg.joblib"), "sklearn"
    if name == "micro_mlp":
        import torch

        ck = torch.load(f"{OUT_DIR}/epss_kev_v2_mlp.pth",
                        map_location="cpu", weights_only=False)
        net = torch.nn.Sequential(
            torch.nn.Linear(len(FEATS), 64), torch.nn.ReLU(),
            torch.nn.Dropout(0.1),
            torch.nn.Linear(64, 32), torch.nn.ReLU(),
            torch.nn.Linear(32, 1))
        net.load_state_dict(ck["state_dict"])
        net.eval()
        mu = np.array(ck["mu"], dtype=np.float32)
        sd = np.array(ck["sd"], dtype=np.float32)
        return (net, mu, sd), "torch"
    raise ValueError(name)


def score(model, kind, X):
    if kind == "sklearn":
        return model.predict_proba(X)[:, 1]
    net, mu, sd = model
    import torch

    with torch.no_grad():
        t = torch.tensor((X - mu) / sd, dtype=torch.float32)
        return torch.sigmoid(net(t).squeeze(-1)).numpy()


def main():
    reg = json.load(open(REGISTRY))
    entry = next((m for m in reg["models"] if m.get("type") == "epss_kev_v2"), None)
    if not entry:
        print("В registry нет epss_kev_v2 — калибровка невозможна")
        return 1
    print(f"Победитель: {entry['winner']} (AUC={entry['results'][0]['auc']})",
          flush=True)

    data = pd.read_pickle(PICKLE)
    val = data[data["cohort"].isin(entry["val_cohorts"])].copy()
    Xv = val[FEATS].fillna(-1).values
    yv = val["label"].values
    print(f"Val: {len(val)} строк, {yv.sum()} позитивов", flush=True)

    model, kind = load_winner(entry)
    s = score(model, kind, Xv)

    # Изотоническая калибровка на val (после отбора модели это честно)
    from sklearn.isotonic import IsotonicRegression
    iso = IsotonicRegression(out_of_bounds="clip")
    iso.fit(s, yv)
    s_cal = iso.predict(s)
    joblib.dump(iso, f"{OUT_DIR}/epss_kev_v2_isotonic.joblib")
    from sklearn.metrics import brier_score_loss
    print(f"Brier до/после калибровки: {brier_score_loss(yv, s):.5f} → "
          f"{brier_score_loss(yv, s_cal):.5f}", flush=True)

    # Операционные пороги: минимальный K, дающий целевую precision@K
    order = np.argsort(-s_cal)
    ys = yv[order]
    ss = s_cal[order]
    cum_tp = np.cumsum(ys)
    ks = np.arange(1, len(ys) + 1)
    prec = cum_tp / ks

    thresholds = {"winner": entry["winner"],
                  "brier_raw": round(float(brier_score_loss(yv, s)), 5),
                  "brier_cal": round(float(brier_score_loss(yv, s_cal)), 5),
                  "operating_points": {}}
    for tgt in TARGETS:
        ok = np.where(prec >= tgt)[0]
        if len(ok) == 0:
            thresholds["operating_points"][f"p{int(tgt*100)}"] = None
            print(f"  precision>={tgt}: недостижимо", flush=True)
            continue
        K = int(ks[ok[-1]])  # последний K с prec>=tgt — максимальный охват
        thresholds["operating_points"][f"p{int(tgt*100)}"] = {
            "threshold": round(float(ss[K - 1]), 5),
            "K": K,
            "precision": round(float(prec[K - 1]), 4),
            "recall": round(float(cum_tp[K - 1] / max(ys.sum(), 1)), 4),
        }
        print(f"  precision>={tgt}: порог={ss[K-1]:.4f} K={K} "
              f"recall={cum_tp[K-1]/max(ys.sum(),1):.3f}", flush=True)

    json.dump(thresholds, open(THRESH_OUT, "w"), indent=1)
    print(f"Сохранено: {THRESH_OUT}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
