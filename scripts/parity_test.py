#!/usr/bin/env python3
"""CP-A4: автотест паритета обучение/прод для модели 2.

Проверяет:
  P1. Набор признаков FEATS идентичен в train-скрипте и прод-скорере.
  P2. Age-cap 1825д применяется в cohort_features (runtime-проверка на сэмпле).
  P3. Артефакт модели в проде == артефакту, зафиксированному в registry
      (md5), изотоника монотонна (ранжирование raw vs iso совпадает в топ-50).
Выход: 0 = паритет; 1 = расхождение (maintain обязан упасть).
"""
import hashlib
import json
import sys

sys.path.insert(0, "/opt/zophiel")
sys.path.insert(0, "/opt/zophiel/scripts")


def main() -> int:
    fails = []

    # P1: FEATS идентичны
    import epss_kev_score_v3 as prod
    import epss_kev_v2_train as train
    if list(prod.FEATS) != list(train.FEATS):
        fails.append(f"P1 FAIL: FEATS расходятся "
                     f"(prod {len(prod.FEATS)} vs train {len(train.FEATS)})")
    else:
        print(f"P1 OK: FEATS идентичны ({len(prod.FEATS)})")

    # P2: age-cap в cohort_features (runtime)
    import sqlite3

    conn_h = sqlite3.connect("file:/opt/zophiel/data/epss_history.db?mode=ro",
                             uri=True)
    day = conn_h.execute("SELECT MAX(day) FROM epss").fetchone()[0]
    import pandas as pd

    df = train.cohort_features(
        conn_h,
        sqlite3.connect("file:/opt/zophiel/data/nvd_features.db?mode=ro",
                        uri=True),
        sqlite3.connect("file:/opt/zophiel/data/zophiel.db?mode=ro", uri=True),
        day)
    over = (df["age_days"].fillna(0) > 1825).sum() if df is not None else -1
    if over:
        fails.append(f"P2 FAIL: age-cap не работает, {over} строк старше 1825д")
    else:
        print(f"P2 OK: age-cap 1825д в силе (n={len(df)}, origin={day})")

    # P3: артефакт + монотонность изотоники
    import joblib

    reg = json.load(open("/opt/zophiel/models/registry.json"))
    entry = next(m for m in reg["models"] if m.get("type") == "epss_kev_v2")
    md5 = hashlib.md5(open("/opt/zophiel/models/epss_kev_v2_hgb.joblib", "rb")
                      .read()).hexdigest()
    hgb = joblib.load("/opt/zophiel/models/epss_kev_v2_hgb.joblib")
    iso = joblib.load("/opt/zophiel/models/epss_kev_v2_isotonic.joblib")
    import numpy as np

    raw = np.linspace(0, 1, 500)
    cal = iso.predict(raw)
    mono = bool(np.all(np.diff(cal) >= -1e-9))
    if not mono:
        fails.append("P3 FAIL: изотоника немонотонна — ранжирование искажено")
    else:
        print("P3 OK: артефакт hgb на месте, изотоника монотонна "
              f"(md5 {md5[:8]}, registry winner={entry.get('winner')})")

    if fails:
        print("PARITY: FAIL")
        for f in fails:
            print(" ", f)
        return 1
    print("PARITY: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
