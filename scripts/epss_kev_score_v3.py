#!/usr/bin/env python3
"""Прод-скоринг EPSS->KEV v3: GRU (лучший ранжировщик) primary + hist_gbm fallback.

GRU (2b): P@100=0.30, R@1000=1.0 на когортах 08-09.2026 — операционная модель.
hgb (2a): AUC=0.968 + изотоническая калибровка (Brier 0.00005) — второе мнение.

Поток: когорта на сегодня (cohort_features) -> кандидаты (EPSS >= 0.05 или
delta7 > 0) -> траектории 60д -> GRU-скор -> изотоника hgb для сравнения ->
hot_feed топ-50 по GRU. Идемпотентен (append-only feed), крон каждые 2ч.
"""
from __future__ import annotations

import json
import sqlite3
import sys
import time

import numpy as np
import pandas as pd

sys.path.insert(0, "/opt/zophiel")
sys.path.insert(0, "/opt/zophiel/scripts")

OUT_DIR = "/opt/zophiel/models"
HIST_DB = "/opt/zophiel/data/epss_history.db"
NVD_DB = "/opt/zophiel/data/nvd_features.db"
MAIN_DB = "/opt/zophiel/data/zophiel.db"
HOT_FEED = "/opt/zophiel/data/hot_feed.jsonl"
TOP_N = 50
ALERTING_ENABLED = False  # CP-A3 (цепь, 09.10): recall@100 не бьёт baseline
                           # с доверительным превосходством; ранжировщик = аннотация
MIN_EPSS = 0.05
WIN = 60
AGE_MAX_DAYS = 1825  # KEV-добавления почти всегда свежие; старички — OOD-сатурация GRU


class GRUNet:
    def __init__(self, n_static: int):
        import torch
        import torch.nn as nn

        self.torch = torch
        self.gru = nn.GRU(input_size=2, hidden_size=32, batch_first=True)
        self.head = nn.Sequential(
            nn.Linear(32 + n_static, 32), nn.ReLU(), nn.Dropout(0.1),
            nn.Linear(32, 1))

    def load(self, state_dict):
        self.gru.load_state_dict(
            {k[len("gru."):]: v for k, v in state_dict.items() if k.startswith("gru.")})
        self.head.load_state_dict(
            {k[len("head."):]: v for k, v in state_dict.items() if k.startswith("head.")})

    def logits(self, e1, e2, s):
        t = self.torch
        with t.no_grad():
            x = t.stack([e1, e2], dim=2)
            _, h = self.gru(x)
            z = t.cat([h.squeeze(0), s], dim=1)
            return self.head(z).squeeze(-1).numpy()


def trajectories(conn, T: str, cves: set) -> pd.DataFrame:
    Td = pd.Timestamp(T)
    lo = (Td - pd.Timedelta(days=WIN - 1)).date().isoformat()
    days = [(Td - pd.Timedelta(days=WIN - 1 - i)).date().isoformat() for i in range(WIN)]
    rows = pd.read_sql_query(
        "SELECT cve, day, epss FROM epss WHERE day>=? AND day<=?",
        conn, params=(lo, T))
    rows = rows[rows["cve"].isin(cves)]
    piv = rows.pivot_table(index="cve", columns="day", values="epss")
    piv = piv.reindex(columns=days)
    epss_m = piv.ffill(axis=1).bfill(axis=1).fillna(0.0).values.astype(np.float32)
    has_m = (~piv.isna()).values.astype(np.float32)
    return pd.DataFrame({
        "cve": piv.index,
        "traj": list(np.concatenate([epss_m, has_m], axis=1)),
        "has_epss": has_m.sum(axis=1) > 0,
    })


from epss_kev_v2_train import FEATS, add_onehots, cohort_features  # noqa: E402


def main() -> int:
    import joblib
    import torch

    from epss_kev_v2_train import FEATS, add_onehots, cohort_features

    conn_h = sqlite3.connect(f"file:{HIST_DB}?mode=ro", uri=True)
    conn_h.execute("PRAGMA busy_timeout=60000")
    # свежайший доступный снапшот EPSS (сегодняшний публикуется не сразу)
    today = conn_h.execute(
        "SELECT MAX(day) FROM epss").fetchone()[0] or time.strftime("%Y-%m-%d")
    print(f"as-of день: {today}", flush=True)
    conn_n = sqlite3.connect(f"file:{NVD_DB}?mode=ro", uri=True)
    conn_m = sqlite3.connect(f"file:{MAIN_DB}?mode=ro", uri=True)
    for c in (conn_n, conn_m):
        c.execute("PRAGMA busy_timeout=60000")

    df = cohort_features(conn_h, conn_n, conn_m, today)
    if df is None:
        print("когорта пуста")
        return 1
    df = add_onehots(df)
    kev = set(pd.read_sql_query(
        "SELECT cve FROM cve_facts WHERE kev_date IS NOT NULL", conn_m)["cve"])
    df = df[~df["cve"].isin(kev)].copy()
    print(f"когорта сегодня: {len(df)} CVE (не-KEV)", flush=True)

    # кандидаты на траектории: уже горячие по EPSS
    cand = df[(df["epss_t"].fillna(0) >= MIN_EPSS) | (df["delta7"].fillna(0) > 0)]
    cand = cand[cand["age_days"].fillna(0) <= AGE_MAX_DAYS]
    print(f"кандидаты (EPSS>={MIN_EPSS} или delta7>0): {len(cand)}", flush=True)
    if cand.empty:
        print("нет кандидатов")
        return 0

    # === GRU-скор ===
    ck = torch.load(f"{OUT_DIR}/epss_kev_v2b_gru.pth", map_location="cpu",
                    weights_only=False)
    STATIC = ck["static"]
    mu_s = np.array(ck["mu_s"], dtype=np.float32)
    sd_s = np.array(ck["sd_s"], dtype=np.float32)

    tr = trajectories(conn_h, today, set(cand["cve"]))
    cand = cand.merge(tr, on="cve", how="left")
    cand = cand[cand["has_epss"] == True]  # noqa: E712
    S = cand[STATIC].fillna(-1).values.astype(np.float32)
    S = (S - mu_s) / sd_s
    E = np.stack(cand["traj"].values)
    E1 = torch.tensor(E[:, :WIN])
    E2 = torch.tensor(E[:, WIN:])

    net = GRUNet(len(STATIC))
    net.load(ck["state_dict"])
    cand["gru_logit"] = net.logits(E1, E2, torch.tensor(S))
    cand["gru_score"] = 1 / (1 + np.exp(-cand["gru_logit"]))
    print(f"GRU-аннотация выставлена: {len(cand)}", flush=True)

    # === hgb + изотоника (второе мнение) ===
    try:
        hgb = joblib.load(f"{OUT_DIR}/epss_kev_v2_hgb.joblib")
        iso = joblib.load(f"{OUT_DIR}/epss_kev_v2_isotonic.joblib")
        X = cand[FEATS].fillna(-1).values
        cand["hgb_prob"] = iso.predict(hgb.predict_proba(X)[:, 1])
    except FileNotFoundError:
        cand["hgb_prob"] = float("nan")

    top = cand.sort_values("hgb_prob", ascending=False).head(TOP_N)
    print(f"\n=== ТОП-{TOP_N}: ПРЕДСКАЗАНИЕ ВХОДА В KEV (hgb primary, горизонт 30д) ===")
    for r in top.itertuples():
        mark = "!!!" if r.hgb_prob > 0.5 else "HI!" if r.hgb_prob > 0.1 else "   "
        gru_s = f"{r.gru_score:.3f}"
        print(f"  {mark} {r.cve:<20} EPSS={r.epss_t:.3f} d7={r.delta7 or 0:+.3f} "
              f"CVSS={r.cvss_base or 0:.1f} hGB={r.hgb_prob:.3f} GRU={gru_s}")

    print(f"\nранжирование: hgb (rolling-validated); "
          f"GRU>0.1 в топе: {(top.gru_score > 0.1).sum()} (аннотация)")

    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    n_fed = 0
    if ALERTING_ENABLED:
      with open(HOT_FEED, "a") as f:
        for r in top.itertuples():
            n_fed += 1
            f.write(json.dumps({
                "ts": now, "cve": r.cve, "stage": 4, "stage_name": "PRE-EXPLOITED",
                "epss": round(float(r.epss_t or 0), 4),
                "cvss": round(float(r.cvss_base or 0), 1),
                "kev_probability": round(float(r.hgb_prob), 4),
                "gru_annotation": round(float(r.gru_score), 4),
                "ranker": "hgb_rolling_validated",
                "detail": "hgb: вероятность KEV {:.2%} за 30 дней "
                          "(rolling-validated)".format(r.hgb_prob),
            }, ensure_ascii=False) + "\n")
    # R8/CP-B1: point-in-time лог всех скорингуемых кандидатов (append-only)
    import sqlite3 as _sq

    logc = _sq.connect("/opt/zophiel/data/zophiel.db", timeout=60)
    cand_sorted = cand.sort_values("hgb_prob", ascending=False).reset_index(drop=True)
    cand["rank_hgb"] = cand_sorted["cve"].map(
        {c: i + 1 for i, c in enumerate(cand_sorted["cve"])})
    gru_order = cand.sort_values("gru_score", ascending=False)["cve"].tolist()
    rank_gru = {c: i + 1 for i, c in enumerate(gru_order)}
    now_s = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    cols = ["epss_t", "epss_prev1", "epss_prev7", "delta1", "delta7",
            "mean30", "max30", "mean7", "mean23", "slope7_23", "n_days30",
            "age_days", "n_refs", "has_cvss", "cvss_base", "threatfox"]
    rows = []
    for r in cand.itertuples():
        feats = {c: (None if (val := getattr(r, c, None)) is None or
                     (isinstance(val, float) and val != val) else
                     round(float(val), 6)) for c in cols}
        rows.append((now_s, today, r.cve,
                     int(getattr(r, "rank_hgb", 0) or 0),
                     rank_gru.get(r.cve, 0),
                     round(float(r.hgb_prob), 6) if hasattr(r, "hgb_prob") and
                     r.hgb_prob == r.hgb_prob else None,
                     round(float(r.gru_score), 6),
                     json.dumps(feats, ensure_ascii=False), "hgb_v2_primary"))
    logc.executemany(
        """INSERT INTO cands_log (scored_at, origin_day, cve, rank_hgb,
             rank_gru, hgb_prob, gru_score, features, model_version)
           VALUES (?,?,?,?,?,?,?,?,?)""", rows)
    logc.commit()
    print(f"cands_log: +{len(rows)} кандидатов (R8, снапшот на {today})")

    print(f"hot_feed: {n_fed} записей (hgb-ранжирование, возраст<={AGE_MAX_DAYS}д)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
