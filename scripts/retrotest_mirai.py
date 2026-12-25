#!/usr/bin/env python3
"""Ретротест 1.1.а (ТЗ): росло ли внимание к классу «IoT default credentials + open Telnet»
на данных, датированных РАНЕЕ пика Mirai (сентябрь–октябрь 2016)?

Proxy-метод (LLM-классификация — этап 3, здесь словарный прокси, зафиксирован в ТЗ как
допустимое упрощение ретротеста): item считается относящимся к классу, если заголовок/текст
совпадают с regex-группой «IoT-жертва» И «техника/угроза». Анализируются только items
с published_at < cutoff (по умолчанию 2016-09-01 — до первых сообщений о Mirai 20.09).

  python scripts/retrotest_mirai.py --cutoff 2016-09-01
"""

import argparse
import re
from collections import Counter

VICTIM = re.compile(
    r"\b(iot|internet[- ]of[- ]things|dvr|cctv|ip[- ]camera|webcam|router|dlink|tp[-]?link|"
    r"xiongmai|hisilicon|netgear|foscam|baby monitor|smart (tv|device|home)|embedded device)\b",
    re.I,
)
TECH = re.compile(
    r"\b(telnet|default (password|credential|login|user)|factory password|hardcoded password|"
    r"botnet|brute[- ]?force|worm|malware|backdoor|root(ed|kit)?|vulnerab|exploit|hack(ed|er|ing)?|"
    r"compromis|mirai|bashlite|gafgyt|qbot|lzrd|lede(hydra)?)\b",
    re.I,
)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cutoff", default="2016-09-01")
    ap.add_argument("--start", default="2014-01-01")
    args = ap.parse_args()

    import sqlite3

    from common import ROOT  # noqa: F401

    conn = sqlite3.connect("data/zophiel.db")
    rows = conn.execute(
        """SELECT i.title, i.body, i.published_at, s.name AS src
           FROM items i JOIN sources s ON s.id = i.first_source_id
           WHERE i.published_at >= ? AND i.published_at < ? AND i.is_duplicate = 0""",
        (args.start, args.cutoff),
    ).fetchall()
    print(f"Окно анализа: {args.start} .. {args.cutoff}, items: {len(rows)}")

    monthly = Counter()
    monthly_class = Counter()
    samples = []
    for title, body, pub, src in rows:
        text = (title or "") + " " + (body or "")[:1500]
        month = pub[:7]
        monthly[month] += 1
        if VICTIM.search(text) and TECH.search(text):
            monthly_class[month] += 1
            if month >= "2016-04":
                samples.append((pub[:10], src, title))

    print("\nМесяц     items  класс  доля")
    for month in sorted(monthly):
        n, c = monthly[month], monthly_class[month]
        bar = "#" * int(c * 2)
        print(f"{month}  {n:>6}  {c:>5}  {c / n:>5.1%}  {bar}")

    def mean(months):
        vals = [monthly_class.get(m, 0) for m in months]
        return sum(vals) / max(len(vals), 1)

    base_2014 = mean([f"2014-{m:02d}" for m in range(1, 13)])
    base_2015 = mean([f"2015-{m:02d}" for m in range(1, 13)])
    q1_2016 = mean([f"2016-{m:02d}" for m in range(1, 5)])
    may_aug_2016 = mean([f"2016-{m:02d}" for m in range(5, 9)])
    aug_2016 = monthly_class.get("2016-08", 0)

    print(f"\nБазлайн: 2014 в среднем {base_2014:.1f}/мес, 2015 — {base_2015:.1f}/мес")
    print(f"2016: янв–апр {q1_2016:.1f}/мес, май–авг {may_aug_2016:.1f}/мес, август {aug_2016}")

    ratio = may_aug_2016 / max(base_2015, 1e-9)
    verdict = (
        "СИГНАЛ ЕСТЬ: устойчивый рост внимания к классу за месяцы до пика"
        if may_aug_2016 >= 1.5 * max(base_2015, 0.5) and aug_2016 > base_2015
        else "СЛАБЫЙ/НЕТ: рост не достиг порога x1.5 к базлайну"
    )
    print(f"Отношение май–авг 2016 к среднему 2015: x{ratio:.2f}")
    print(f"Вердикт: {verdict}")

    print("\nПримеры совпавших items (апрель–август 2016, до пика):")
    for pub, src, title in sorted(samples)[-15:]:
        print(f"  {pub} [{src}] {(title or '')[:90]}")

    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
