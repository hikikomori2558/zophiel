#!/usr/bin/env python3
"""novelty_in_class (ТЗ 3.5.4): несходство item внутри СВОЕГО attack_class.

Отличает «новая статья про старый класс» (низкая внутриклассовая новизна) от
«первой статьи, определяющей сдвиг класса» (высокая). Метки — предсказания лучшей
локальной модели (models/registry.json); исторический проход переиспользует
алгоритм Novelty Engine на подкорпусах по классам.

  python scripts/novelty_in_class.py
"""

import time
from collections import defaultdict

import numpy as np

from common import ROOT  # noqa: F401

from zophiel import config
from zophiel.classify import load_classifier, predict_batch
from zophiel.db import connect, init_db
from zophiel.novelty import NoveltyConfig, historical_pass, load_corpus


def main() -> int:
    init_db()
    conn = connect()
    try:
        model, meta = load_classifier()
        print(f"Классификатор v{meta['version']} ({meta.get('model','?')}), "
              f"val_f1={meta['val_f1']}, порог гейтинга {meta.get('conf_threshold')}")

        corpus = load_corpus(conn)
        print(f"Корпус: {len(corpus)} items")
        X = np.vstack([vec for _, _, vec in corpus])
        labels, conf = predict_batch(model, X)
        print("Предсказания готовы")

        ncfg_raw = config.settings().get("novelty", {})
        ncfg = NoveltyConfig(window_days=int(ncfg_raw.get("window_days", 90)),
                             top_k=int(ncfg_raw.get("top_k", 5)),
                             min_window=10)

        by_class = defaultdict(list)
        for (dt, iid, vec), lab in zip(corpus, labels):
            by_class[lab].append((dt, iid, vec))

        total = 0
        t0 = time.time()
        for cls, sub in sorted(by_class.items(), key=lambda kv: -len(kv[1])):
            results = historical_pass(sub, ncfg)
            conn.executemany(
                "UPDATE items SET novelty_in_class = ? WHERE id = ?",
                [(nov, iid) for iid, nov in results if nov is not None],
            )
            n = sum(1 for _, nov in results if nov is not None)
            total += n
            print(f"  {cls:<22} {len(sub):>6} items, внутриклассовая новизна: {n}")
        conn.commit()
        print(f"OK: novelty_in_class записана для {total} items ({time.time()-t0:.0f}с)")

        # топ «сдвигов класса» за последние 90 дней корпуса
        rows = conn.execute(
            """SELECT i.title, i.published_at, i.novelty_in_class FROM items i
               WHERE i.novelty_in_class IS NOT NULL AND i.is_duplicate = 0
                 AND i.passed_prefilter = 1
                 AND i.published_at >= date((SELECT MAX(published_at) FROM items), '-90 day')
               ORDER BY i.novelty_in_class DESC LIMIT 10""").fetchall()
        print("\nТоп-10 внутриклассовых сдвигов (свежий срез):")
        for r in rows:
            print(f"  {r['novelty_in_class']:.3f} {r['published_at'][:10]} {(r['title'] or '')[:80]}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
