#!/usr/bin/env python3
"""Lead-time и rolling-origin оценка модели 2 (hist_gbm).

Для каждого origin T (раз в 2 недели, июнь–сентябрь): скорим кандидатов
as-of T, берём top-K (K=100/500/1000). Для каждого CVE, вошедшего в KEV
в (T, T+30]: lead = kev_date − первый T, когда CVE был в top-K.
Плюс: bootstrap-CI для P@100/R@1000 на вал-когортах и паритет age-фильтра
(валидация была без age-cap; прод с cap 1825д — сравниваем оба).
"""
import json
import sqlite3
import sys
import time
from datetime import timedelta

import joblib
import numpy as np
import pandas as pd

sys.path.insert(0, "/opt/zophiel")
sys.path.insert(0, "/opt/zophiel/scripts")
from epss_kev_v2_train import FEATS, cohort_features, add_onehots

HIST = "/opt/zophiel/data/epss_history.db"
NVD = "/opt/zophiel/data/nvd_features.db"
MAIN = "/opt/zophiel/data/zophiel.db"
MODEL = "/opt/zophiel/models/epss_kev_v2_hgb.joblib"

ORIGINS = ["2026-06-01", "2026-06-15", "2026-06-29", "2026-07-13",
           "2026-07-27", "2026-08-10", "2026-08-24", "2026-09-07"]
TOPS = (100, 500, 1000)
AGE_CAP = 1825


def main():
    t0 = time.time()
    conn_h = sqlite3.connect(f"file:{HIST}?mode=ro", uri=True)
    conn_n = sqlite3.connect(f"file:{NVD}?mode=ro", uri=True)
    conn_m = sqlite3.connect(f"file:{MAIN}?mode=ro", uri=True)
    for c in (conn_h, conn_n, conn_m):
        c.execute("PRAGMA busy_timeout=60000")

    model = joblib.load(MODEL)
    kev = pd.read_sql_query(
        "SELECT cve, kev_date FROM cve_facts WHERE kev_date IS NOT NULL", conn_m)
    kev["kd"] = pd.to_datetime(kev["kev_date"])

    # top-множества по origin: {cve: first_origin_in_topK}
    first_top = {K: {} for K in TOPS}
    val_frames = {}
    for T in ORIGINS:
        df = cohort_features(conn_h, conn_n, conn_m, T)
        if df is None or df.empty:
            print(f"origin {T}: пусто", flush=True)
            continue
        df = add_onehots(df)
        df["origin"] = T
        X = df[FEATS].fillna(-1).values
        df["score"] = model.predict_proba(X)[:, 1]
        df = df.sort_values("score", ascending=False).reset_index(drop=True)
        for K in TOPS:
            for cve in df["cve"].head(K):
                prev = first_top[K].get(cve)
                if prev is None or T < prev:
                    first_top[K][cve] = T
        if T in ("2026-08-01", "2026-09-01"):
            pass
        val_frames[T] = df
        print(f"origin {T}: rows={len(df)} [{time.time()-t0:.0f}с]", flush=True)

    # lead time: все KEV с kd > origin_min (оцениваем всех, кто мог быть спрогнозирован)
    origin_min = min(ORIGINS)
    entrants = kev[kev["kd"] > pd.Timestamp(origin_min)]
    print(f"\nKEV-entrant'ов после {origin_min}: {len(entrants)}")

    for K in TOPS:
        leads, never = [], 0
        for _, r in entrants.iterrows():
            ft = first_top[K].get(r["cve"])
            if ft is None:
                never += 1
                continue
            leads.append((r["kd"] - pd.Timestamp(ft)).days)
        leads = np.array(leads)
        print(f"\n=== top-{K} ===")
        print(f"  в топе хоть раз: {len(leads)}/{len(entrants)} "
              f"({len(leads)/len(entrants)*100:.0f}%), никогда: {never}")
        if len(leads):
            print(f"  lead дней: медиана={np.median(leads):.0f} "
                  f"IQR=[{np.percentile(leads,25):.0f}..{np.percentile(leads,75):.0f}] "
                  f"min={leads.min()} max={leads.max()}")
            for thr in (7, 14, 30):
                print(f"  lead>={thr}д: {(leads >= thr).mean()*100:.0f}%")
            print(f"  lead<2д (бесполезно): {(leads < 2).mean()*100:.0f}%")

    # bootstrap-CI на вал-когортах (P@100, R@1000), с age-cap и без
    rng = np.random.RandomState(42)
    print("\n=== bootstrap-CI (1000 ресэмплов рядов) и паритет age-фильтра ===")
    val = pd.concat([df for T, df in val_frames.items()
                     if T in ("2026-08-10", "2026-08-24", "2026-09-07")])
    # union-window: лейблы = KEV в (origin, origin+30] для каждого ряда
    labels = []
    for _, r in val.iterrows():
        kd = kev.loc[kev.cve == r["cve"], "kd"]
        labels.append(int(((kd > pd.Timestamp(r["origin"])) &
                           (kd <= pd.Timestamp(r["origin"]) + timedelta(days=30))).any()))
    val["label"] = labels
    for cap_name, mask in (("без age-cap (как в валидации)", val["age_days"].notna()),
                           ("age<=1825д (как в проде)", val["age_days"].fillna(0) <= AGE_CAP)):
        sub = val[mask]
        order = np.argsort(-sub["score"].values)
        ys = sub["label"].values[order]
        p100 = ys[:100].mean() if len(ys) >= 100 else np.nan
        r1000 = ys[:1000].sum() / max(ys.sum(), 1)
        pos = int(ys.sum())
        # bootstrap по рядам
        bs_p, bs_r = [], []
        idx = np.arange(len(ys))
        for _ in range(1000):
            samp = rng.choice(idx, size=len(idx), replace=True)
            yy = ys[samp]
            oo = np.argsort(-sub["score"].values[samp])
            yys = yy[oo]
            bs_p.append(yys[:100].mean() if len(yys) >= 100 else 0)
            bs_r.append(yys[:1000].sum() / max(yy.sum(), 1) if yy.sum() else 0)
        print(f"  {cap_name}: n={len(sub)} поз={pos} | P@100={p100:.3f} "
              f"CI[{np.percentile(bs_p,2.5):.3f}..{np.percentile(bs_p,97.5):.3f}] | "
              f"R@1000={r1000:.3f} CI[{np.percentile(bs_r,2.5):.3f}..{np.percentile(bs_r,97.5):.3f}]")

    # сколько позитивов старше cap — теряет ли прод фичи
    pos_rows = val[val["label"] == 1]
    old = (pos_rows["age_days"] > AGE_CAP).sum()
    print(f"\nпозитивов в вал-окнах: {len(pos_rows)}, из них старше 1825д "
          f"(отрезаются прод-фильтром): {old}")


if __name__ == "__main__":
    main()
