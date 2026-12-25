#!/usr/bin/env python3
"""Один цикл сбора (ТЗ 3.1). Идемпотентен: повторный прогон ничего не дублирует.

Примеры:
  python scripts/run_collector.py --force            # все источники, игнорируя интервалы
  python scripts/run_collector.py --only arxiv-cs-cr hacker-news
  python scripts/run_collector.py --type rss
"""

import argparse
import sys

from common import ROOT  # noqa: F401

from zophiel.collector import run_cycle


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", nargs="*", help="имена источников (как в sources.yaml)")
    ap.add_argument("--type", nargs="*", dest="types", help="типы источников (rss/arxiv/hn)")
    ap.add_argument("--force", action="store_true", help="игнорировать poll_interval")
    args = ap.parse_args()

    summary = run_cycle(only=args.only, types=args.types, force=args.force)

    errors = 0
    for name, st in summary.items():
        if st.get("status") == "skipped_interval":
            print(f"  = {name}: интервал ещё не прошёл, skipped")
            continue
        if st.get("status") == "error":
            errors += 1
            print(f"  ! {name}: ошибка (см. sources.last_status)")
            continue
        print(f"  + {name}: seen={st['seen']} new={st['new']} dup={st['dup']} "
              f"passed_prefilter={st['passed']}")
    print(f"Источников: {len(summary)}, с ошибками: {errors}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
