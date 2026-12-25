#!/usr/bin/env python3
"""Каузальный ретро-тест lex-velocity на 15 исторических событиях (утренний приоритет 1).

Методология — как у backtest_events/retro_cluster_momentum: НИКАКИХ данных после
даты раскрытия D. Для каждого события:
  1. Каузальный граф кластеров на items с published_at <= D (period-прогоны, кэш).
  2. Словарь РОЖДЕНИЙ терминов по корпусу <= D (свой проход, cutoff по D).
  3. z lex-velocity для ЖИВЫХ кластеров графа <= D (zophiel.lexnov.lex_velocity
     с first_seen<=D и head=D).
  4. Синтетический уровень уровня(level_D): те же 5 NOVEL_CLASSES synthetic_injection,
     «опубликованные» в W1=[D-14,D] против словаря <=D; level = min z по классам.
     Benign-набор против того же словаря — FP-контроль (ожидание z << level).
  5. Событийные кластеры = содержат >=1 item с паттерном события и published<=D
     (строгая лексическая релевантность, урок retro_cluster_momentum).
  DETECTED <=> max z(событийных кластеров) >= level_D.

Дополнительно (превью приоритета 2, без эмбеддингов): МЕЖИСТОЧНИКОВАЯ
КОНВЕРГЕНЦИЯ — U1 = число УНИКАЛЬНЫХ источников паттерн-потока в [D-30,D],
U0 = их же темп на 30д в [D-120,D-30); сигнал <=> U1 >= 3 и U1 >= 1.8*U0rate.

  python scripts/retro_lex_velocity.py [--write docs/retro_lex_velocity.md]
"""

import argparse
import re
import subprocess
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta

from common import ROOT  # noqa: F401

# те же события/паттерны, что в backtest_events.py
EVENTS = [
    ("WannaCry/EternalBlue", "2017-05-12", ["wannacry", "wanna cry", "eternalblue"]),
    ("Spectre/Meltdown", "2018-01-03", ["spectre", "meltdown"]),
    ("SolarWinds SUNBURST", "2020-12-13", ["solarwinds", "sunburst", "solorigate"]),
    ("ProxyLogon/Hafnium", "2021-03-02", ["proxylogon", "hafnium", "cve-2021-26855"]),
    ("PrintNightmare", "2021-06-21", ["printnightmare", "spooler rce"]),
    ("Log4Shell", "2021-12-09", ["log4shell", "log4j rce"]),
    ("Spring4Shell", "2022-03-29", ["spring4shell", "cve-2022-22965"]),
    ("Follina MSDT", "2022-05-27", ["follina", "cve-2022-30190"]),
    ("GoAnywhere MFT", "2023-02-01", ["goanywhere", "cve-2023-0669"]),
    ("PaperCut", "2023-04-19", ["papercut", "cve-2023-27350"]),
    ("MOVEit/Cl0p", "2023-05-31", ["moveit", "cve-2023-34362"]),
    ("Citrix Bleed", "2023-10-16", ["citrix bleed", "cve-2023-4966"]),
    ("Ivanti SSRF chain", "2024-01-03", ["ivanti", "cve-2023-46805"]),
    ("xz-utils backdoor", "2024-03-29", ["xz backdoor", "cve-2024-3094", "liblzma"]),
    ("PAN-OS GlobalProtect", "2024-04-12", ["cve-2024-3400", "globalprotect"]),
]

TOKEN_RE = re.compile(r"[a-z][a-z0-9\-]{2,}")


def causal_first_seen(conn, until: str):
    """Словарь рождений терминов по корпусу <= until. Каузально: термин рождён
    в дату первой публикации <= until."""
    fs = {}
    for r in conn.execute(
            """SELECT published_at, title, body FROM items
               WHERE is_duplicate=0 AND passed_prefilter=1
                 AND published_at IS NOT NULL AND published_at <= ?
               ORDER BY published_at, id""", (until + "T23:59:59Z",)):
        seen = set(TOKEN_RE.findall(((r["title"] or "") + "\n" + (r["body"] or "")).lower()))
        d = r["published_at"][:10]
        for t in seen:
            if t not in fs:
                fs[t] = d
    return fs


def graph_for(conn, until: str):
    period = f"2005-01-01:{until}"
    r = conn.execute(
        "SELECT run_id FROM graph_runs WHERE json_extract(params,'$.period')=? "
        "ORDER BY built_at DESC LIMIT 1", (period,)).fetchone()
    if r:
        return r["run_id"], True
    out = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "graph_clusters.py"),
         "--min-sim", "0.55", "--resolution", "2.0", "--period", period],
        cwd=str(ROOT), capture_output=True, text=True)
    if out.returncode:
        raise RuntimeError("graph_clusters failed for " + period)
    r = conn.execute(
        "SELECT run_id FROM graph_runs WHERE json_extract(params,'$.period')=? "
        "ORDER BY built_at DESC LIMIT 1", (period,)).fetchone()
    return r["run_id"], False


def convergence(conn, pats, d: date):
    """Межисточниковая конвергенция паттерн-потока (уникальные источники)."""
    cond = " OR ".join(f"lower(i.title) LIKE '%{x}%'" for x in pats)
    rows = conn.execute(
        f"""SELECT i.published_at p, i.first_source_id s FROM items i
            WHERE i.is_duplicate=0 AND i.passed_prefilter=1
              AND i.published_at IS NOT NULL AND i.published_at <= '{d.isoformat()}'
              AND ({cond})""").fetchall()
    u1 = {r["s"] for r in rows if (d - timedelta(days=30)).isoformat() <= r["p"][:10]}
    u0 = {r["s"] for r in rows
          if (d - timedelta(days=120)).isoformat() <= r["p"][:10] < (d - timedelta(days=30)).isoformat()}
    u0rate = len(u0) / 3.0
    fire = len(u1) >= 3 and len(u1) >= 1.8 * u0rate
    return len(u1), len(u0), fire


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", default="docs/retro_lex_velocity.md")
    args = ap.parse_args()

    import sqlite3

    from synthetic_injection import BENIGN_DOCS, NOVEL_CLASSES, fill
    from zophiel import config
    from zophiel.lexnov import lex_velocity
    from zophiel.textutil import strip_html

    conn = sqlite3.connect(config.db_path(), timeout=120)
    conn.row_factory = sqlite3.Row

    lines = ["# Каузальный ретро-тест lex-velocity (15 событий)", "",
             "Полный cutoff по дате раскрытия D: граф <=D, словарь рождений <=D, "
             "окна W1/W0 относительно D. Синтетический уровень пересчитан на КАЖДУЮ "
             "дату (5 классов, «опубликованных» в W1<=D); FP-контроль — benign-набор "
             "против того же словаря. DETECTED <=> z(событийного кластера) >= level_D. "
             "Доп. столбец CONV — межисточниковая конвергенция (>=3 уникальных "
             "источников за 30д и рост >= x1.8 к базовому темпу).", "", "```",
             f"{'Событие':<24}{'D':<11}{'клст':>5}{'z_ev':>7}{'lvl_D':>7}{'FP':>4}"
             f"{'LEX':>5}{'U1':>4}{'CONV':>6}"]
    results = []
    for name, pub, pats in EVENTS:
        d = date.fromisoformat(pub)
        run_id, cached = graph_for(conn, pub)
        rows = conn.execute(
            f"""SELECT gc.cluster c, i.title, i.body, i.published_at p
                FROM graph_clusters gc JOIN items i ON i.id=gc.item_id
                WHERE gc.run_id=? AND i.is_duplicate=0
                  AND i.published_at <= '{pub}'""", (run_id,)).fetchall()
        cluster_items = defaultdict(list)
        for r in rows:
            cluster_items[r["c"]].append((r["p"], (r["title"] or "") + "\n" + (r["body"] or "")))

        fs = causal_first_seen(conn, pub)

        # синтетика + benign + реальный граф в ОДНОМ вызове: общая шкала std
        # (как в валидации lex_velocity; отдельная калибровка по 5 классам
        # вырождается — std~0, уровень бессмысленный)
        import random as _rnd

        d14 = (d - timedelta(days=14)).isoformat()
        joint = dict(cluster_items)
        for k, docs in NOVEL_CLASSES.items():
            made = []
            while len(made) < 12:
                for doc in docs:
                    if len(made) >= 12:
                        break
                    made.append(fill(doc, _rnd.Random(hash(k) & 0xFFFF)))
            joint[f"__syn__{k}"] = [(d14, m) for m in made]
        joint["__benign__"] = [(d14, fill(b, _rnd.Random(1))) for b in BENIGN_DOCS]
        stats, meta = lex_velocity(conn, joint, first_seen=fs, head=pub + "T23:59:59Z")

        syn_z = [v["z"] for k, v in stats.items()
                 if str(k).startswith("__syn__") and v["z"] is not None]
        level = min(syn_z) if syn_z else None
        ben_z = [v["z"] for k, v in stats.items()
                 if str(k) == "__benign__" and v["z"] is not None]
        fp = bool(ben_z and level is not None and max(ben_z) >= level)

        # событийные кластеры: строгая лексическая релевантность <= D
        cond = " OR ".join(f"lower(i.title) LIKE '%{x}%'" for x in pats)
        ev_clusters = {r["c"] for r in conn.execute(
            f"""SELECT DISTINCT gc.cluster c FROM graph_clusters gc
                JOIN items i ON i.id=gc.item_id
                WHERE gc.run_id=? AND i.published_at <= '{pub}' AND ({cond})""",
            (run_id,))}
        ev_z = [stats[c]["z"] for c in ev_clusters
                if c in stats and stats[c]["z"] is not None]
        z_ev = max(ev_z) if ev_z else None
        lex_hit = bool(z_ev is not None and level is not None and z_ev >= level)

        u1, u0, conv = convergence(conn, pats, d)
        verdict_lex = "ОГОНЬ" if lex_hit else ("—" if z_ev is None else "нет")
        s = (f"{name:<24}{pub:<11}{len(ev_clusters):>5}"
             f"{(f'{z_ev:.2f}' if z_ev is not None else '—'):>7}"
             f"{(f'{level:.2f}' if level is not None else '—'):>7}"
             f"{'да' if fp else 'нет':>4}{verdict_lex:>5}{u1:>4}{'да' if conv else '—':>6}")
        print(("  [кэш] " if cached else "  [новый] ") + s)
        lines.append(s)
        results.append(dict(name=name, pub=pub, lex=lex_hit, conv=conv,
                            z=z_ev, level=level, fp=fp, n_clusters=len(ev_clusters)))

    lex_hits = [r for r in results if r["lex"]]
    conv_hits = [r for r in results if r["conv"]]
    fps = [r for r in results if r["fp"]]
    summary = [
        "```", "",
        "## Итог",
        f"- **lex-velocity каузально: {len(lex_hits)}/{len(results)}** событий "
        f"(z событийного кластера >= per-date синтетического уровня).",
        f"- Межисточниковая конвергенция (уникальные источники): "
        f"**{len(conv_hits)}/{len(results)}**.",
        f"- FP-контроль benign: {len(fps)} дат из {len(results)} с ложным пересечением "
        "уровня (ожидание 0).",
        "",
        "## Как читать (правило утра)",
        "- Если lex-velocity ~0/15 при FP 0: сигнал на синтетике НЕ переносится на "
        "историю — направление закрывается, --lex-boost не включать.",
        "- Если >0 и с осмысленными событиями: кандидат на prod-включение как "
        "аннотация, с пометкой каких именно событий он достиг.",
        "- Конвергенция по источникам — независимый от эмбеддингов сигнал; его цифра "
        "здесь — первая каузальная оценка.",
    ]
    for s in summary:
        print(s)
        lines.append(s)

    if args.write:
        out = ROOT / args.write
        out.write_text("\n".join(lines), encoding="utf-8")
        print(f"\nОтчёт: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
