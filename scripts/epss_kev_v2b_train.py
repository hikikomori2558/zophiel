#!/usr/bin/env python3
"""Модель 2b: GRU на траекториях EPSS (60 дней) + статические фичи.
Читает когорты из epss_kev_v2_cohorts.pkl (продукт 2a v2) и окно траекторий
из epss_history.db. Вал: те же когорты 2026-08/09. Сравнение с 2a и бейзлайном.
"""
import json
import sqlite3
import sys
import time

import numpy as np
import pandas as pd

sys.path.insert(0, "/opt/zophiel")
from epss_kev_v2_train import metrics, FEATS  # общие метрики и список фич

HIST_DB = "/opt/zophiel/data/epss_history.db"
PICKLE = "/opt/zophiel/data/epss_kev_v2_cohorts.pkl"
OUT_DIR = "/opt/zophiel/models"
REGISTRY = f"{OUT_DIR}/registry.json"
LOG = "/var/log/zophiel_epss_kev_v2b.log"

WIN = 60  # дней траектории
STATIC = ["epss_t", "delta1", "delta7", "mean30", "max30", "slope7_23",
          "age_days", "n_refs", "has_cvss", "cvss_base", "threatfox",
          "cwc_infrastructure", "cwc_technical_boundary", "cwc_trust_boundary",
          "cwc_other"]


def trajectories(conn, T, cves, seed_neg, neg_per_pos=20):
    """Матрица траекторий [N, WIN] (epss, has_data) для выборки когорты."""
    Td = pd.Timestamp(T)
    lo = (Td - pd.Timedelta(days=WIN - 1)).date().isoformat()
    day_idx = {((Td - pd.Timedelta(days=WIN - 1 - i)).date().isoformat()): i
               for i in range(WIN)}

    rows = pd.read_sql_query(
        "SELECT cve, day, epss FROM epss WHERE day>=? AND day<=?",
        conn, params=(lo, T))
    rows = rows[rows["cve"].isin(cves)]
    piv = rows.pivot_table(index="cve", columns="day", values="epss")
    piv = piv.reindex(columns=list(day_idx.keys()))

    epss_m = piv.ffill(axis=1).bfill(axis=1).fillna(0.0).values.astype(np.float32)
    has_m = (~piv.isna()).values.astype(np.float32)
    has_any = has_m.sum(axis=1) > 0

    df = pd.DataFrame({"cve": piv.index,
                       "traj": list(np.concatenate([epss_m, has_m], axis=1)),
                       "has_epss": has_any})
    return df


def main():
    t0 = time.time()
    torch_seed = 42
    import torch
    import torch.nn as nn
    torch.manual_seed(torch_seed)

    conn = sqlite3.connect(f"file:{HIST_DB}?mode=ro", uri=True)
    conn.execute("PRAGMA busy_timeout=60000")

    data = pd.read_pickle(PICKLE)
    train_cohorts = sorted(data[data["cohort"] <= "2026-07-31"]["cohort"].unique())
    val_cohorts = sorted(data[data["cohort"] > "2026-07-31"]["cohort"].unique())
    print(f"Train когорты: {train_cohorts} | Val: {val_cohorts}", flush=True)

    def prep(cohorts, seed0):
        parts = []
        for i, T in enumerate(cohorts):
            df = data[data["cohort"] == T]
            rng = np.random.RandomState(seed0 + i)
            pos = df[df["label"] == 1]
            neg = df[df["label"] == 0]
            n_neg = min(len(neg), 20 * max(len(pos), 1))
            neg = neg.iloc[rng.choice(len(neg), size=n_neg, replace=False)]
            sel = pd.concat([pos, neg])
            tr = trajectories(conn, T, set(sel["cve"]), seed0 + i)
            sel = sel.merge(tr, on="cve", how="left")
            sel = sel[sel["has_epss"] == True]  # noqa: E712
            parts.append(sel)
        return pd.concat(parts, ignore_index=True)

    tr = prep(train_cohorts, 1000)
    va = prep(val_cohorts, 2000)
    print(f"Train: {len(tr)} ({tr['label'].sum()} поз) | "
          f"Val: {len(va)} ({va['label'].sum()} поз) [{time.time()-t0:.0f}с]",
          flush=True)

    def to_tensors(df, mu_s, sd_s):
        S = df[STATIC].fillna(-1).values.astype(np.float32)
        if mu_s is None:
            mu_s, sd_s = S.mean(0), S.std(0) + 1e-6
        S = (S - mu_s) / sd_s
        E = np.stack(df["traj"].values)  # [N, 2*WIN]
        E1 = E[:, :WIN]
        E2 = E[:, WIN:]
        return (torch.tensor(E1), torch.tensor(E2), torch.tensor(S),
                torch.tensor(df["label"].values, dtype=torch.float32),
                mu_s, sd_s)

    E1t, E2t, St, yt, mu_s, sd_s = to_tensors(tr, None, None)
    E1v, E2v, Sv, yv, _, _ = to_tensors(va, mu_s, sd_s)

    class Net(nn.Module):
        def __init__(self):
            super().__init__()
            self.gru = nn.GRU(input_size=2, hidden_size=32, batch_first=True)
            self.head = nn.Sequential(
                nn.Linear(32 + len(STATIC), 32), nn.ReLU(), nn.Dropout(0.1),
                nn.Linear(32, 1))

        def forward(self, e1, e2, s):
            x = torch.stack([e1, e2], dim=2)  # [N, WIN, 2]
            _, h = self.gru(x)
            z = torch.cat([h.squeeze(0), s], dim=1)
            return self.head(z).squeeze(-1)

    net = Net()
    n_params = sum(p.numel() for p in net.parameters())
    pos_w = torch.tensor([(len(yt) - yt.sum()) / max(yt.sum(), 1)],
                         dtype=torch.float32)
    lossf = nn.BCEWithLogitsLoss(pos_weight=pos_w)
    opt = torch.optim.AdamW(net.parameters(), lr=2e-3, weight_decay=1e-4)

    best_ap = -1
    best_state = None
    from sklearn.metrics import average_precision_score
    for ep in range(60):
        net.train()
        perm = torch.randperm(len(E1t))
        for bs in range(0, len(perm), 1024):
            idx = perm[bs:bs + 1024]
            opt.zero_grad()
            loss = lossf(net(E1t[idx], E2t[idx], St[idx]), yt[idx])
            loss.backward()
            nn.utils.clip_grad_norm_(net.parameters(), 1.0)
            opt.step()
        if (ep + 1) % 10 == 0:
            net.eval()
            with torch.no_grad():
                s = torch.sigmoid(net(E1v, E2v, Sv)).numpy()
            ap = average_precision_score(yv.numpy(), s)
            print(f"  ep {ep+1}/60 val AP={ap:.4f}", flush=True)
            if ap > best_ap:
                best_ap = ap
                best_state = {k: v.clone() for k, v in net.state_dict().items()}

    if best_state:
        net.load_state_dict(best_state)
    net.eval()
    with torch.no_grad():
        score = torch.sigmoid(net(E1v, E2v, Sv)).numpy()
    res = metrics(yv.numpy(), score, "gru_2b")
    res["params"] = n_params

    torch.save({"state_dict": net.state_dict(), "static": STATIC, "win": WIN,
                "mu_s": mu_s.tolist(), "sd_s": sd_s.tolist(),
                "params": n_params, "val": res},
               f"{OUT_DIR}/epss_kev_v2b_gru.pth")

    # Сравнение с победителем 2a
    reg = json.load(open(REGISTRY))
    v2 = next((m for m in reg["models"] if m.get("type") == "epss_kev_v2"), None)
    v2_auc = v2["results"][0]["auc"] if v2 else None
    base_auc = None
    if v2:
        for r in v2["results"]:
            if r["name"] == "baseline_epss":
                base_auc = r["auc"]
    print(f"\n2b GRU: AUC={res['auc']} | 2a победитель: AUC={v2_auc} | "
          f"бейзлайн EPSS: {base_auc}", flush=True)
    verdict = v2_auc is not None and res["auc"] >= v2_auc and res["auc"] > base_auc
    print(f"ВЕРДИКТ 2b: {'ПРИНЯТО (лучше 2a)' if verdict else 'не превзошёл 2a'}",
          flush=True)

    reg["models"].append({
        "version": 2, "type": "epss_kev_v2b_gru",
        "path": f"{OUT_DIR}/epss_kev_v2b_gru.pth",
        "params": n_params,
        "val": res,
        "data_size": int(len(tr)),
        "trained_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "status": "accepted" if verdict else "rejected"})
    json.dump(reg, open(REGISTRY, "w"), indent=1)

    with open(LOG, "a") as f:
        f.write(f"{time.strftime('%FT%TZ')} 2b: AUC={res['auc']} "
                f"2a={v2_auc} ПРИНЯТО={verdict}\n")


if __name__ == "__main__":
    main()
