#!/usr/bin/env python3
"""Модель 2a v2: EPSS->KEV прогнозист с честной темпоральной валидацией.

Дизайн (когортное прогнозирование, без утечки будущего):
  as-of дата T; когорта = CVE, опубликованные <= T-30d, с EPSS-историей на T.
  Фичи строго из данных <= T. Лейбл: попадание в KEV в окне (T, T+30].
  Train: когорты 2025-11..2026-07. Val: 2026-08, 2026-09 (октябрь цензурирован).

Модели: baseline (сырой EPSS), logreg, HistGradientBoosting (референс),
микро-MLP (деплой). Метрики: AUC, P@100/500/1000, recall@1000, Brier.
"""
import json
import sqlite3
import sys
import time

import numpy as np
import pandas as pd

sys.path.insert(0, "/opt/zophiel")

HIST_DB = "/opt/zophiel/data/epss_history.db"
NVD_DB = "/opt/zophiel/data/nvd_features.db"
MAIN_DB = "/opt/zophiel/data/zophiel.db"
OUT_DIR = "/opt/zophiel/models"
LOG = "/var/log/zophiel_epss_kev_v2.log"

TRAIN_COHORTS = ["2025-11-01", "2025-12-01", "2026-01-01", "2026-02-01",
                 "2026-03-01", "2026-04-01", "2026-05-01", "2026-06-01",
                 "2026-07-01"]
VAL_COHORTS = ["2026-08-01", "2026-09-01"]
NEG_PER_POS = 20
HORIZON = 30

TOP_CWE = ["CWE-79", "CWE-89", "CWE-125", "CWE-787", "CWE-20", "CWE-78",
           "CWE-22", "CWE-352", "CWE-434", "CWE-862", "CWE-94", "CWE-639",
           "CWE-269", "CWE-502", "CWE-190", "CWE-119", "CWE-200", "CWE-287",
           "CWE-400", "CWE-77", "CWE-306", "CWE-798", "CWE-843", "CWE-476",
           "CWE-121"]


def cohort_features(conn_h, conn_n, conn_m, T):
    """Собирает фичи когорты на дату T (строго данные <= T)."""
    Td = pd.Timestamp(T)
    day1 = (Td - pd.Timedelta(days=1)).date().isoformat()
    day7 = (Td - pd.Timedelta(days=7)).date().isoformat()
    day30 = (Td - pd.Timedelta(days=30)).date().isoformat()
    pub_cut = day30

    cur = pd.read_sql_query(
        "SELECT cve, epss FROM epss WHERE day=?", conn_h, params=(T,))
    if cur.empty:
        return None
    cur = cur.rename(columns={"epss": "epss_t"})

    prev1 = pd.read_sql_query(
        "SELECT cve, epss FROM epss WHERE day=?", conn_h, params=(day1,))
    prev1 = prev1.rename(columns={"epss": "epss_prev1"})

    prev7 = pd.read_sql_query(
        "SELECT cve, epss FROM epss WHERE day=?", conn_h, params=(day7,))
    prev7 = prev7.rename(columns={"epss": "epss_prev7"})

    stats30 = pd.read_sql_query(
        """SELECT cve, COUNT(*) n_days30, AVG(epss) mean30, MAX(epss) max30
           FROM epss WHERE day>? AND day<=? GROUP BY cve""",
        conn_h, params=(day30, T))

    last7 = pd.read_sql_query(
        """SELECT cve, AVG(epss) mean7 FROM epss
           WHERE day>? AND day<=? GROUP BY cve""",
        conn_h, params=(day7, T))

    df = (cur.merge(prev1, on="cve", how="left")
             .merge(prev7, on="cve", how="left")
             .merge(stats30, on="cve", how="left")
             .merge(last7, on="cve", how="left"))
    df["delta1"] = df["epss_t"] - df["epss_prev1"]
    df["delta7"] = df["epss_t"] - df["epss_prev7"]
    # slope: mean7 (последние 7д) vs mean первых 23д окна
    early23 = pd.read_sql_query(
        """SELECT cve, AVG(epss) mean23 FROM epss
           WHERE day>? AND day<=? GROUP BY cve""",
        conn_h, params=(day30, day7))
    df = df.merge(early23, on="cve", how="left")
    df["slope7_23"] = df["mean7"] - df["mean23"]

    # NVD фичи
    nvd = pd.read_sql_query("SELECT * FROM nvd_feat", conn_n)
    df = df.merge(nvd, on="cve", how="left")
    df["age_days"] = (Td - pd.to_datetime(df["published"], errors="coerce")) \
        .dt.days.clip(lower=0)
    df["has_cvss"] = df["cvss_base"].notna().astype(int)

    # threatfox из главной БД
    tf = pd.read_sql_query(
        "SELECT cve, threatfox FROM cve_facts WHERE threatfox=1", conn_m)
    df = df.merge(tf, on="cve", how="left")
    df["threatfox"] = df["threatfox"].fillna(0)

    # KEV-лейбл по окну (T, T+30]
    hi = (Td + pd.Timedelta(days=HORIZON)).date().isoformat()
    kev = pd.read_sql_query(
        "SELECT cve, kev_date FROM cve_facts WHERE kev_date IS NOT NULL", conn_m)
    kev["kd"] = pd.to_datetime(kev["kev_date"], errors="coerce")
    pos = kev[(kev["kd"] > Td) & (kev["kd"] <= pd.Timestamp(hi))]["cve"].unique()
    ever_kev_before = kev[kev["kd"] <= Td]["cve"].unique()

    # CWE класс
    cwel = pd.read_sql_query(
        "SELECT cve, taxonomy_class, cwe_ids FROM cwe_labels", conn_m)
    cwel = cwel.drop_duplicates("cve")
    df = df.merge(cwel, on="cve", how="left")

    # Когорта: CVE возрастом >= 1д и <= AGE_MAX_DAYS (паритет с прод-скорингом:
    # cap 1825д фикс. ревью 08.10 — раньше в валидации не применялся).
    df = df[df["published"].notna() & (df["published"] <= (Td - pd.Timedelta(days=1)).date().isoformat())]
    df = df[df["age_days"].fillna(0) <= 1825]
    df["label"] = df["cve"].isin(set(pos)).astype(int)
    df = df[~df["cve"].isin(set(ever_kev_before))]  # уже в KEV на T — не задача
    # CVE, ставшие KEV позже окна, остаются валидными негативами для этой когорты

    return df


def add_onehots(df):
    for comp, cats in (("av", ["N", "L", "P", "A"]), ("ac", ["L", "H"]),
                       ("pr", ["N", "L", "H"]), ("ui", ["N", "R"]),
                       ("s", ["U", "C"]), ("c", ["N", "L", "H"]),
                       ("i", ["N", "L", "H"]), ("a", ["N", "L", "H"])):
        for cat in cats:
            df[f"{comp}_{cat}"] = (df[comp] == cat).astype(int)
    for cls in ("infrastructure", "technical_boundary", "trust_boundary"):
        df[f"cwc_{cls}"] = (df["taxonomy_class"] == cls).astype(int)
    df["cwc_other"] = df["taxonomy_class"].isna().astype(int)
    ids = df.get("cwe_ids")
    if ids is not None:
        try:
            parsed = ids.apply(lambda s: json.loads(s)[0] if s and s.startswith("[") else None)
        except Exception:
            parsed = None
        if parsed is not None:
            df["cwe1"] = parsed
    for c in TOP_CWE:
        df[f"cwe_{c}"] = (df["cwe1"] == c).astype(int)
    df["threatfox"] = df["threatfox"].fillna(0).astype(int)
    return df


FEATS = (["epss_t", "epss_prev1", "epss_prev7", "delta1", "delta7",
          "mean30", "max30", "mean7", "mean23", "slope7_23", "n_days30",
          "age_days", "n_refs", "has_cvss", "cvss_base", "threatfox"]
         + [f"{c}_{k}" for c, ks in
            (("av", "N L P A".split()), ("ac", "L H".split()),
             ("pr", "N L H".split()), ("ui", "N R".split()),
             ("s", "U C".split()), ("c", "N L H".split()),
             ("i", "N L H".split()), ("a", "N L H".split()))
            for k in ks]
         + ["cwc_infrastructure", "cwc_technical_boundary",
            "cwc_trust_boundary", "cwc_other"]
         + [f"cwe_{c}" for c in TOP_CWE])


def sample_neg(df, seed):
    rng = np.random.RandomState(seed)
    pos = df[df["label"] == 1]
    neg = df[df["label"] == 0]
    n_neg = min(len(neg), NEG_PER_POS * max(len(pos), 1))
    neg = neg.iloc[rng.choice(len(neg), size=n_neg, replace=False)]
    return pd.concat([pos, neg]).sample(frac=1, random_state=seed)


def metrics(y, score, name):
    from sklearn.metrics import roc_auc_score, average_precision_score
    y = np.asarray(y)
    s = np.asarray(score)
    auc = roc_auc_score(y, s)
    ap = average_precision_score(y, s)
    order = np.argsort(-s)
    ys = y[order]
    P = {}
    for K in (100, 500, 1000):
        Kc = min(K, len(ys))
        P[K] = ys[:Kc].mean()
    rec = ys[:1000].sum() / max(ys.sum(), 1)
    print(f"  {name:<12} AUC={auc:.4f} AP={ap:.4f} "
          f"P@100={P[100]:.4f} P@500={P[500]:.4f} P@1000={P[1000]:.4f} "
          f"R@1000={rec:.4f} (позитивов {ys.sum()}/{len(ys)})", flush=True)
    return {"name": name, "auc": round(auc, 4), "ap": round(ap, 4),
            "p100": round(P[100], 4), "p500": round(P[500], 4),
            "p1000": round(P[1000], 4), "r1000": round(rec, 4)}


def main():
    t0 = time.time()
    # read-only: не конфликтуем с ежедневным вакуумом, который пишет в эту БД
    conn_h = sqlite3.connect(f"file:{HIST_DB}?mode=ro", uri=True)
    conn_n = sqlite3.connect(f"file:{NVD_DB}?mode=ro", uri=True)
    conn_m = sqlite3.connect(f"file:{MAIN_DB}?mode=ro", uri=True)
    for c in (conn_h, conn_n, conn_m):
        c.execute("PRAGMA busy_timeout=60000")

    days_have = conn_h.execute("SELECT COUNT(DISTINCT day) FROM epss").fetchone()[0]
    print(f"EPSS-история: {days_have} дней", flush=True)

    parts = []
    for i, T in enumerate(TRAIN_COHORTS + VAL_COHORTS):
        df = cohort_features(conn_h, conn_n, conn_m, T)
        if df is None or df.empty:
            print(f"  когорта {T}: пусто — пропуск", flush=True)
            continue
        df["cohort"] = T
        parts.append(df)
        print(f"  когорта {T}: {len(df)} строк, "
              f"позитивов {df['label'].sum()}", flush=True)

    data = pd.concat(parts, ignore_index=True)
    data = add_onehots(data)
    data.to_pickle("/opt/zophiel/data/epss_kev_v2_cohorts.pkl")
    print(f"Всего: {len(data)} строк, фич {len(FEATS)} "
          f"[{time.time()-t0:.0f}с]", flush=True)

    tr = data[data["cohort"].isin(TRAIN_COHORTS)]
    va = data[data["cohort"].isin(VAL_COHORTS)].copy()
    tr_s = pd.concat([sample_neg(g, i) for i, (_, g)
                      in enumerate(tr.groupby("cohort"))], ignore_index=True)
    print(f"Train (субдискрет.): {len(tr_s)} ({tr_s['label'].sum()} поз) | "
          f"Val: {len(va)} ({va['label'].sum()} поз)", flush=True)

    Xtr, ytr = tr_s[FEATS].fillna(-1).values, tr_s["label"].values
    Xva, yva = va[FEATS].fillna(-1).values, va["label"].values
    results = []

    # 1) Baseline: сырой EPSS
    results.append(metrics(yva, va["epss_t"].values, "baseline_epss"))

    # 2) LogReg
    from sklearn.linear_model import LogisticRegression
    from sklearn.preprocessing import StandardScaler
    from sklearn.pipeline import make_pipeline
    lr = make_pipeline(
        StandardScaler(),
        LogisticRegression(max_iter=2000, class_weight="balanced", C=0.5))
    lr.fit(Xtr, ytr)
    results.append(metrics(yva, lr.predict_proba(Xva)[:, 1], "logreg"))

    # 3) HistGradientBoosting
    from sklearn.ensemble import HistGradientBoostingClassifier
    hgb = HistGradientBoostingClassifier(
        max_iter=400, learning_rate=0.06, max_leaf_nodes=31,
        min_samples_leaf=50, l2_regularization=1.0,
        class_weight="balanced", random_state=42)
    hgb.fit(Xtr, ytr)
    results.append(metrics(yva, hgb.predict_proba(Xva)[:, 1], "hist_gbm"))

    # 4) Микро-MLP (деплой-кандидат)
    import torch
    import torch.nn as nn
    torch.manual_seed(42)
    dev = torch.device("cpu")
    mu, sd = Xtr.mean(0), Xtr.std(0) + 1e-6
    Xtr_n = (Xtr - mu) / sd
    Xva_n = (Xva - mu) / sd
    Xt = torch.tensor(Xtr_n, dtype=torch.float32)
    yt = torch.tensor(ytr, dtype=torch.float32)
    Xv = torch.tensor(Xva_n, dtype=torch.float32)
    net = nn.Sequential(
        nn.Linear(len(FEATS), 64), nn.ReLU(), nn.Dropout(0.1),
        nn.Linear(64, 32), nn.ReLU(),
        nn.Linear(32, 1))
    n_params = sum(p.numel() for p in net.parameters())
    pos_w = torch.tensor([(len(ytr) - ytr.sum()) / max(ytr.sum(), 1)],
                         dtype=torch.float32)
    lossf = nn.BCEWithLogitsLoss(pos_weight=pos_w)
    opt = torch.optim.AdamW(net.parameters(), lr=3e-3, weight_decay=1e-4)
    for ep in range(120):
        net.train()
        perm = torch.randperm(len(Xt))
        for bs in range(0, len(perm), 4096):
            idx = perm[bs:bs + 4096]
            opt.zero_grad()
            loss = lossf(net(Xt[idx]).squeeze(-1), yt[idx])
            loss.backward()
            opt.step()
    net.eval()
    with torch.no_grad():
        score = torch.sigmoid(net(Xv).squeeze(-1)).numpy()
    res = metrics(yva, score, "micro_mlp")
    res["params"] = n_params
    results.append(res)
    torch.save({"state_dict": net.state_dict(), "feats": FEATS,
                "mu": mu.tolist(), "sd": sd.tolist(),
                "params": n_params, "results": results},
               f"{OUT_DIR}/epss_kev_v2_mlp.pth")
    import joblib
    joblib.dump(hgb, f"{OUT_DIR}/epss_kev_v2_hgb.joblib")
    joblib.dump(lr, f"{OUT_DIR}/epss_kev_v2_logreg.joblib")

    # Победитель по AUC
    best = max(results, key=lambda r: r["auc"])
    print(f"\nПОБЕДИТЕЛЬ: {best['name']} (AUC={best['auc']})", flush=True)

    # Калибровка победителя (изотоника на тренировочном когортном хвосте)
    cal = tr[tr["cohort"].isin(TRAIN_COHORTS[-2:])]
    cal = pd.concat([sample_neg(g, 100 + i) for i, (_, g)
                     in enumerate(cal.groupby("cohort"))], ignore_index=True)
    Xc = cal[FEATS].fillna(-1).values
    from sklearn.isotonic import IsotonicRegression
    if best["name"] == "hist_gbm":
        score_cal = hgb.predict_proba(Xc)[:, 1]
    elif best["name"] == "logreg":
        score_cal = lr.predict_proba(Xc)[:, 1]
    else:
        with torch.no_grad():
            score_cal = torch.sigmoid(
                net(torch.tensor((Xc - mu) / sd, dtype=torch.float32))
                .squeeze(-1)).numpy()
    iso = IsotonicRegression(out_of_bounds="clip")
    iso.fit(score_cal, cal["label"].values)
    joblib.dump(iso, f"{OUT_DIR}/epss_kev_v2_isotonic.joblib")

    verdict = best["auc"] > results[0]["auc"] and best["auc"] >= 0.90
    print(f"ВЕРДИКТ: {'ПРИНЯТО' if verdict else 'ОТКЛОНЕНО'} "
          f"(AUC>{results[0]['auc']:.4f} базлайна и >=0.90)", flush=True)

    reg = json.load(open(f"{OUT_DIR}/registry.json"))
    reg["models"].append({
        "version": 2, "type": "epss_kev_v2",
        "path": f"{OUT_DIR}/epss_kev_v2_hgb.joblib"
                if best["name"] == "hist_gbm"
                else f"{OUT_DIR}/epss_kev_v2_mlp.pth",
        "winner": best["name"],
        "results": results,
        "features": len(FEATS),
        "train_cohorts": TRAIN_COHORTS,
        "val_cohorts": VAL_COHORTS,
        "data_size": int(len(tr_s)),
        "trained_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "status": "accepted" if verdict else "rejected"})
    json.dump(reg, open(f"{OUT_DIR}/registry.json", "w"), indent=1)
    print("Registry обновлён", flush=True)

    with open(LOG, "a") as f:
        f.write(f"{time.strftime('%FT%TZ')} v2: winner={best['name']} "
                f"AUC={best['auc']} ПРИНЯТО={verdict}\n")


if __name__ == "__main__":
    main()
