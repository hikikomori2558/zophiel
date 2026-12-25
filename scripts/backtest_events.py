#!/usr/bin/env python3
"""Каузальный бэктест (методология ретротеста 1.1.а, план п.1 — переписан 2026-09-30).

Отличие от старой версии: НЕ ищем «статью рядом с известной датой».
Для каждого события с датой публичного раскрытия D:

  1. CUTOFF — в расчёт попадают только items с published_at <= D (система «живёт»
     в день раскрытия; строго-ранний вариант < D считается отдельно).
  2. MOMENTUM — боевой surge-предикат emerging_topics.py, применённый к тематическому
     потоку события (pattern-stream вместо графа: граф нельзя честно пересобрать
     на каждую историческую дату — фиксируется как оговорка):
       cnt30 = упоминания в [D-30, D]
       base  = среднее за 30д в [D-150, D-30)
       FIRE  <=> cnt30 >= 8 И cnt30 >= 1.8 * base          (продакшн-пороги)
     Дополнительно ( НЕ продакшн, для диагностики): sub = сигнал есть, но ниже порога.
  3. NOVELTY — каузальная по построению (каждый item считался против окна ДО него):
     max novelty среди упоминаний <= D против бара p95 корпуса (0.360).
  4. KEV — независимая ветка B: лаг kev_date к D.

  Вердикт DETECTED — только MOMENTUM с боевыми порогами на данных <= D
  (это единственный путь, которым продакшн реально алертит ветку A).
  DETECTED_EARLY — то же на данных < D.

  FP-КОНТРОЛЬ: тот же боевой предикат прогоняется по бенign-темам (без событий)
  на тех же датах — сколько фиров на пустом месте (шум-рейт предиката).

  python scripts/backtest_events.py [--write docs/backtest.md]
"""

import argparse
import random
import statistics
from datetime import date, timedelta

from common import ROOT  # noqa: F401

# (name, public_date, cve|None, [LIKE-паттерны в нижнем регистре])
EVENTS = [
    ("WannaCry/EternalBlue", "2017-05-12", "CVE-2017-0144",
     ["wannacry", "wanna cry", "eternalblue", "cve-2017-0144"]),
    ("Spectre/Meltdown", "2018-01-03", "CVE-2017-5754",
     ["spectre", "meltdown", "cve-2017-5753", "cve-2017-5715"]),
    ("SolarWinds SUNBURST", "2020-12-13", None,
     ["solarwinds", "sunburst", "orion supply", "solorigate"]),
    ("ProxyLogon/Hafnium", "2021-03-02", "CVE-2021-26855",
     ["proxylogon", "hafnium", "cve-2021-26855", "exchange web shells"]),
    ("PrintNightmare", "2021-06-21", "CVE-2021-34527",
     ["printnightmare", "cve-2021-34527", "spooler rce"]),
    ("Log4Shell", "2021-12-09", "CVE-2021-44228",
     ["log4shell", "log4j rce", "cve-2021-44228"]),
    ("Spring4Shell", "2022-03-29", "CVE-2022-22965",
     ["spring4shell", "cve-2022-22965", "spring framework rce"]),
    ("Follina MSDT", "2022-05-27", "CVE-2022-30190",
     ["follina", "cve-2022-30190", "msdt zero"]),
    ("GoAnywhere MFT", "2023-02-01", "CVE-2023-0669",
     ["goanywhere", "cve-2023-0669"]),
    ("PaperCut", "2023-04-19", "CVE-2023-27350",
     ["papercut", "cve-2023-27350"]),
    ("MOVEit/Cl0p", "2023-05-31", "CVE-2023-34362",
     ["moveit", "cve-2023-34362", "cl0p moveit"]),
    ("Citrix Bleed", "2023-10-16", "CVE-2023-4966",
     ["citrix bleed", "cve-2023-4966", "netscaler session"]),
    ("Ivanti SSRF chain", "2024-01-03", "CVE-2023-46805",
     ["ivanti", "cve-2023-46805", "cve-2024-21887", "connect secure ssrf"]),
    ("xz-utils backdoor", "2024-03-29", "CVE-2024-3094",
     ["xz backdoor", "cve-2024-3094", "liblzma", "xz utils backdoor"]),
    ("PAN-OS GlobalProtect", "2024-04-12", "CVE-2024-3400",
     ["cve-2024-3400", "globalprotect command", "pan-os fire"]),
]

# Бенигн-потоки для FP-контроля: устойчивые темы без единичного события-катализатора
BENIGN = [
    "javascript framework", "kubernetes tutorial", "rust compiler",
    "machine learning paper", "typescript release", "linux kernel release",
    "database benchmark", "programming language survey", "open source license",
    "code review tool",
]

NOV_P95 = 0.360  # перцентиль 95 новизны корпуса (каузальной), фиксируется при запуске


def iso(d):
    return d if isinstance(d, date) else date.fromisoformat(d)


def stream_counts(conn, pats, d, upto_inclusive=True):
    """Упоминания паттернов по потоку, доступному на дату d (каузально)."""
    cond = " OR ".join(
        f"lower(i.title) LIKE '%{x}%' OR lower(i.body) LIKE '%{x}%'" for x in pats)
    cap = ("<=" if upto_inclusive else "<") + f"'{d.isoformat()}'"
    rows = conn.execute(
        f"""SELECT substr(i.published_at,1,10) d FROM items i
            WHERE i.is_duplicate=0 AND i.passed_prefilter=1
              AND i.published_at IS NOT NULL AND i.published_at {cap} AND ({cond})"""
    ).fetchall()
    return sorted(r["d"] for r in rows if r["d"])


def momentum_fires(days, d, cnt_min=8, ratio=1.8, win=30, base_days=120):
    """Боевой surge-предикат: cnt в [d-win, d] >= cnt_min И >= ratio * базовой интенсивности."""
    dts = [iso(x) for x in days]
    recent = [x for x in dts if iso(d) - timedelta(days=win) <= x <= iso(d)]
    base_lo, base_hi = iso(d) - timedelta(days=win + base_days), iso(d) - timedelta(days=win)
    base = [x for x in dts if base_lo <= x < base_hi]
    cnt = len(recent)
    base_rate = len(base) / (base_days / win) if base else 0.0
    fired = cnt >= cnt_min and cnt >= ratio * base_rate
    sub = 0 < cnt < cnt_min and cnt >= ratio * max(base_rate, 1.0 / (base_days / win))
    return fired, sub, cnt, round(base_rate, 2)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", help="путь md-файла для отчёта")
    args = ap.parse_args()

    import sqlite3

    from zophiel import config

    conn = sqlite3.connect(config.db_path())
    conn.row_factory = sqlite3.Row

    lines = ["# Каузальный бэктест (методология 1.1.а, боевыми порогами)", "",
             "CUTOFF: в каждый момент времени видны только items с published_at <= даты.",
             "MOMENTUM: cnt30>=8 и cnt30>=1.8*base — пороги продакшн-детектора emerging_topics.",
             "DETECTED = momentum-огонь на данных <= D; EARLY = на данных < D.",
             "nov_max — каузальная новизна потока (бар p95=0.360), вспомогательно.",
             "", "```",
             f"{'Событие':<24}{'публ.':<11}{'cnt30':>6}{'base':>7}{'MOM':>5}{'sub':>5}"
             f"{'EARLY':>7}{'nov_max':>9}{'KEV-публ':>9}"]

    rows = []
    for name, pub, cve, pats in EVENTS:
        d = iso(pub)
        days_le = stream_counts(conn, pats, d, upto_inclusive=True)
        days_lt = [x for x in days_le if x < pub]
        fired, sub, cnt, base = momentum_fires(days_le, d)
        fired_e, _, cnt_e, _ = momentum_fires(days_lt, d) if days_lt else (False, False, 0, 0)
        nov = conn.execute(
            f"""SELECT MAX(i.novelty) m FROM items i
                WHERE i.is_duplicate=0 AND i.passed_prefilter=1
                  AND i.published_at <= '{pub}' AND ({
                    " OR ".join(f"lower(i.title) LIKE '%{x}%'" for x in pats)})"""
        ).fetchone()["m"]
        kev = None
        if cve:
            r = conn.execute("SELECT kev_date FROM cve_facts WHERE cve=?", (cve,)).fetchone()
            kev = r["kev_date"] if r and r["kev_date"] else None
        lk = (iso(kev) - d).days if kev else None
        rows.append(dict(name=name, pub=pub, cnt=cnt, base=base, fired=fired, sub=sub,
                         early=fired_e, nov=round(nov, 3) if nov is not None else None, lk=lk))
        s = (f"{name:<24}{pub:<11}{cnt:>6}{base:>7}{'ОГОНЬ' if fired else '—':>7}"
             f"{'~' if sub else '':>3}{'да' if fired_e else '—':>6}"
             f"{nov if nov is not None else '—':>9}{lk if lk is not None else '—':>9}")
        print(s)
        lines.append(s)

    # FP-контроль: боевой предикат на бенигн-темах в те же даты событий
    rnd = random.Random(42)
    fp_fires = fp_checks = 0
    for pat in BENIGN:
        for _, pub, _, _ in EVENTS[::3]:  # каждая 3-я дата, чтобы не раздувать
            d = iso(pub)
            days = stream_counts(conn, [pat], d)
            fired, _, _, _ = momentum_fires(days, d)
            fp_checks += 1
            fp_fires += 1 if fired else 0

    det = [r for r in rows if r["fired"]]
    early = [r for r in rows if r["early"]]
    subs = [r for r in rows if r["sub"] and not r["fired"]]
    kvs = [r["lk"] for r in rows if r["lk"] is not None]
    novhit = [r for r in rows if r["nov"] and r["nov"] >= NOV_P95]
    summary = [
        "```", "",
        "## Итог (боевые пороги, без подгонки)",
        f"- Событий: {len(rows)}. MOMENTUM-огонь на данных <= D: **{len(det)} "
        f"({len(det)/len(rows):.0%})**, строго раньше D: {len(early)}.",
        f"- Сигнал есть, но ниже боевого порога (sub): {len(subs)} — "
        f"{'никакой диагностики не добавлено в вердикт' if not subs else 'см. таблицу'}.",
        f"- Каузальная новизна потока >= p95 ({NOV_P95}): {len(novhit)} — "
        "вспомогательный признак, НЕ продакшн-алерт.",
        f"- KEV-ветка: медианный лаг {statistics.median(kvs):+.0f} д (n={len(kvs)}).",
        f"- FP-контроль предиктора: {fp_fires} фиров на {fp_checks} бенигн-проверках "
        f"({fp_fires/max(fp_checks,1):.1%} шум-рейт).",
        "",
        "## Оговорки (что этот тест НЕ доказывает)",
        "- Граф кластеров нельзя честно пересобрать на каждую историческую дату, поэтому",
        "  momentum применён к тематическому потоку (pattern-stream), а не к кластерам;",
        "  продакшн-алерт работает по кластерам — тест консервативен к системе.",
        "- Пороги не подгонялись под события (cnt30>=8, x1.8 — как в emerging_topics.py).",
        "- EPSS-история копится только с 2026-09-30: честный ретро-прогон ветки B по",
        "  накопленным рядам запланирован через ~1.5 месяца (cron-напоминание).",
        "- Детекция «в день публичности» текстом требует, чтобы волна УЖЕ шла до D;",
        "  для событий, вспыхнувших мгновенно (Log4Shell), это недостижимо в принципе —",
        "  их ловит ветка B (KEV/EPSS) и fast-watch, а не месячный momentum.",
    ]
    for s in summary:
        print(s)
        lines.append(s)

    if args.write:
        out = ROOT / args.write
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("\n".join(lines), encoding="utf-8")
        print(f"\nОтчёт: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
