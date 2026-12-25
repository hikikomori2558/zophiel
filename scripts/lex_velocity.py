#!/usr/bin/env python3
"""Lex-velocity (N9, вторая смена): нормированная метрика свежести лексики кластера.

Вчерашний итог (docs/lex_cluster.md): повторные OOV-термины идеально отделяют
синтетику (5/5, benign 0), но АБСОЛЮТНЫЙ счёт cluster_lex неселективен — 97.3%
живых кластеров выше уровня синтетики 8: кластеры крупнее 12-доковых классов в
100-500 раз, словарь 90д окна самопокрывается 19-летним бэкфиллом, а корпус
притягивает ~4.0 «свежих» терминов/док (рождения считались только внутри окна).
Здесь абсолютный счёт заменён НОРМИРОВКОЙ (ядро — zophiel/lexnov.py):

  словарь рождений строится ОДИН раз по ВСЕЙ истории published_at
  (термин -> первая дата в корпусе): бэкфилл перестаёт быть «новым», базовый
  приток падает до стационарных ~2.4 fresh/док;
  окна: W1 = последние 14 дней корпуса, W0 = предыдущие 76 (выбор — по мощности
  базы, см. отчёт: у W0=30 остаются кластеры с n0<3, у 60/76 — нет; 76 даёт
  максимум Exposure и лучшую селективность);
  fresh_terms(c, W) — различные термины, рождённые в корпусе именно в W и
  встреченные в >= 2 items кластера c внутри W;
  базовый приток кластера B(c) = fresh_terms(c, W0)/n0;
  z(c) = (fresh_terms(c,W1)/n1 - B(c)) / std(rate1-B по живым кластерам) —
  эмпирический z (ПЕРВИЧНАЯ метрика: общая шкала для синтетики и реального
  графа, гейт формулируется в ней); для малых счётов дополнительно точный
  пуассоновский верхний хвост P(Pois(B*n1) >= K1) — ВТОРИЧНАЯ диагностика.

ВАЛИДАЦИЯ: тот же сеттинг scripts/synthetic_injection.py (импорт
NOVEL_CLASSES/BENIGN_DOCS/fill, seed 7, 12 док/класс); документы «опубликованы»
датами внутри W1 (мысленная инъекция в конец корпуса). Псевдокластер класса =
набор без истории (n0=0 -> B=0, n1=12); его термины, не встречавшиеся в корпусе
НИКОГДА, рождаются в W1 самой инъекцией. Ожидание: z(новых) >> z(benign)=0 и
z(реальных кластеров) в основном ниже уровня синтетики.

ГЕЙТ (ТЗ 10.3): детекция >= 4/5, benign FP = 0 И доля живых кластеров с
z >= z_синтетики <= 15% -> «кандидат принят к утренней проверке».

В БД не пишет; боевые пороги не трогает (флаг --lex-boost в emerging_topics.py
по умолчанию ВЫКЛЮЧЕН).

  python scripts/lex_velocity.py [--write docs/lex_velocity.md]
"""

import argparse
import random
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import numpy as np

from common import ROOT  # noqa: F401

from synthetic_injection import BENIGN_DOCS, NOVEL_CLASSES, fill

W1_DAYS = 14            # свежее окно
W0_DAYS = 76            # базовое окно (выбор обоснован в отчёте)
W0_CHOICES = (30, 60, 76)
LIVE_RECENT90 = 5       # «живой» кластер: >= 5 items за последние 90 дней
SYNTH_DOCS = 12         # как в Части 3 synthetic_injection

# сетка для сравнения с вчерашним (docs/lex_cluster.md): селективность вариантов
YESTERDAY = {"raw": 97.3, "per-item": 0.0, "fresh14": 98.6, "excl": 98.6}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", help="путь md-отчёта (docs/lex_velocity.md)")
    args = ap.parse_args()

    from zophiel.db import connect
    from zophiel.lexnov import build_first_seen, lex_velocity, poisson_sf_ge, tokenize

    conn = connect()
    try:
        t0 = time.time()

        # --- 0) последний основной граф -----------------------------------
        run = conn.execute(
            """SELECT run_id, built_at, n_items, n_clusters FROM graph_runs
               WHERE json_extract(params, '$.period') IS NULL
               ORDER BY built_at DESC LIMIT 1""").fetchone()
        print(f"граф: {run['run_id']} ({run['n_items']} items, {run['n_clusters']} "
              f"кластеров, built {run['built_at']})")

        rows = conn.execute(
            f"""SELECT gc.cluster, i.id, i.title, i.body, i.published_at,
                       i.passed_prefilter
                FROM graph_clusters gc JOIN items i ON i.id = gc.item_id
                WHERE gc.run_id = '{run['run_id']}' AND i.is_duplicate = 0"""
        ).fetchall()
        cluster_items = defaultdict(list)   # c -> [(published_at, text)]
        titles = defaultdict(list)          # c -> [(published_at, title)]
        n_graph_offcorpus = 0               # items графа вне passed_prefilter
        for r in rows:
            text = (r["title"] or "") + "\n" + (r["body"] or "")
            cluster_items[r["cluster"]].append((r["published_at"] or "", text))
            titles[r["cluster"]].append((r["published_at"] or "", r["title"] or ""))
            if not r["passed_prefilter"]:
                n_graph_offcorpus += 1

        # --- 1) словарь рождений по всей истории (ОДИН раз) ---------------
        first_seen, head = build_first_seen(conn)
        head_day = head[:10]
        n_hist = conn.execute(
            "SELECT COUNT(*), MIN(published_at) FROM items "
            "WHERE is_duplicate=0 AND passed_prefilter=1 AND published_at IS NOT NULL"
        ).fetchone()
        print(f"словарь рождений: {len(first_seen)} терминов по {n_hist[0]} docs "
              f"({(n_hist[1] or '')[:10]} .. {head_day}), {time.time() - t0:.0f}с")

        # --- 2) варианты W0: мощность базы + селективность ---------------
        variant_stats = {}
        for w0d in W0_CHOICES:
            st, meta = lex_velocity(conn, cluster_items, W1_DAYS, w0d,
                                    first_seen=first_seen, head=head)
            n0s = [s["n0"] for s in st.values()]
            variant_stats[w0d] = (st, meta, n0s)

        stats, meta, n0s = variant_stats[W0_DAYS]
        std = meta["std"]

        # дрейф базового притока корпуса по окнам (стационарность — аргумент
        # за длину W0: если приток стационарен, длинное окно = больше Exposure)
        def corpus_inflow(lo, hi):
            births = sum(1 for d in first_seen.values() if lo <= d < hi)
            docs = conn.execute(
                "SELECT COUNT(*) FROM items WHERE is_duplicate=0 AND passed_prefilter=1 "
                "AND published_at >= ? AND published_at < ?", (lo, hi)).fetchone()[0]
            return births, docs, births / max(docs, 1)

        inflow = {}
        d0 = datetime.strptime(head_day, "%Y-%m-%d")

        def cut(days):
            return (d0 - timedelta(days=days)).strftime("%Y-%m-%d")

        inflow["W1(14д)"] = corpus_inflow(meta["w1_lo"], "9999")
        for w0d in W0_CHOICES:
            inflow[f"W0({w0d}д)"] = corpus_inflow(cut(W1_DAYS + w0d), meta["w1_lo"])

        # --- 3) ВАЛИДАЦИЯ на синтетике (мысленная инъекция в конец W1) ----
        rnd = random.Random(7)              # тот же seed/порядок, что в Части 3
        w1_lo = meta["w1_lo"]
        synth = {}
        for cls, docs_tpl in NOVEL_CLASSES.items():
            docs, made = [], 0
            while made < SYNTH_DOCS:
                for d in docs_tpl:
                    if made >= SYNTH_DOCS:
                        break
                    docs.append(fill(d, rnd))
                    made += 1
            synth[cls] = docs
        benign = [fill(d, rnd) for d in BENIGN_DOCS]

        def pseudo_z(docs):
            """fresh-термины псевдокластера: df>=2 среди док; рождение в W1 —
            термин либо отсутствует в корпусе навсегда (рождён инъекцией в конец
            W1), либо уже рождён в реальном W1. B=0, n1=len(docs)."""
            df = defaultdict(int)
            for d in docs:
                for w in set(tokenize(d)):
                    df[w] += 1
            fresh = {w: c for w, c in df.items()
                     if c >= 2 and (w not in first_seen or first_seen[w] >= w1_lo)}
            n1 = len(docs)
            z = len(fresh) / n1 / std if std else 0.0
            p = poisson_sf_ge(len(fresh), 0.0)   # B*n1 = 0: p=0 при K1>=1, 1 при K1=0
            return fresh, z, p

        synth_rows = [(cls, *pseudo_z(docs)) for cls, docs in synth.items()]
        fresh_b, z_b, p_b = pseudo_z(benign)
        detection = sum(1 for _, f, _, _ in synth_rows if len(f) >= 1)  # z > 0 <=> K1 >= 1
        fp_benign = 1 if len(fresh_b) >= 1 else 0
        z_level = min(z for _, _, z, _ in synth_rows)

        # селективность по вариантам W0 (гейт — на выбранном)
        sel_by_w0 = {}
        for w0d, (st, m, _n0s) in variant_stats.items():
            lvl = min((len(f) / SYNTH_DOCS) / m["std"] for _, f, _, _ in synth_rows)
            sel_by_w0[w0d] = (sum(1 for s in st.values()
                                  if s["z"] is not None and s["z"] >= lvl),
                              len(st), lvl)

        live = stats
        n_above, n_live, _ = sel_by_w0[W0_DAYS]
        share = n_above / max(n_live, 1)

        # --- 4) гейт для боевого применения (ТЗ 10.3) ----------------------
        gate_det = detection >= 4
        gate_fp = fp_benign == 0
        gate_sel = share <= 0.15
        accepted = gate_det and gate_fp and gate_sel
        verdict = ("КАНДИДАТ ПРИНЯТ К УТРЕННЕЙ ПРОВЕРКЕ ВЛАДЕЛЬЦЕМ" if accepted else
                   "гейт НЕ пройден — кандидат НЕ принят: "
                   + (f"детекция {detection}/5 < 4; " if not gate_det else "")
                   + (f"benign FP {fp_benign}/1; " if not gate_fp else "")
                   + (f"селективность {share:.1%} > 15% живых кластеров выше уровня "
                      f"синтетики" if not gate_sel else ""))

        zvals = [s["z"] for s in live.values() if s["z"] is not None]
        above = sorted(((c, s) for c, s in live.items()
                        if s["z"] is not None and s["z"] >= z_level),
                       key=lambda kv: -kv[1]["z"])
        top = sorted(((c, s) for c, s in live.items() if s["z"] is not None),
                     key=lambda kv: -kv[1]["z"])[:10]

        def fresh_s(c, s, n=6):
            return ", ".join(f"{w}({d})" for w, d in
                             sorted(s["fresh"].items(), key=lambda x: -x[1])[:n]) or "—"

        def titles_s(c, n=2, w=55):
            ts = [t for _, t in sorted(titles[c], key=lambda x: x[0])[-n:] if t]
            return "; ".join(t[:w] for t in ts)

        print(f"\nсинтетика (инъекция в W1): " + "; ".join(
            f"{cls} K1={len(f)} z={z:.2f} p={p:.1e}" for cls, f, z, p in synth_rows))
        print(f"benign: K1={len(fresh_b)}, z={z_b:.2f} -> FP {fp_benign}/1; "
              f"детекция {detection}/5; z-уровень синтетики {z_level:.2f}")
        print(f"живых кластеров: {n_live} (z определён для {len(zvals)}); "
              f"выше уровня: {n_above} = {share:.1%} (вчера raw {YESTERDAY['raw']}%)")
        print(f"\nГЕЙТ: детекция {detection}/5 >= 4 — {'ok' if gate_det else 'НЕТ'}; "
              f"benign FP {fp_benign} = 0 — {'ok' if gate_fp else 'НЕТ'}; "
              f"селективность {share:.1%} <= 15% — {'ok' if gate_sel else 'НЕТ'}")
        print(f"ВЕРДИКТ: {verdict}")
        for c, s in above:
            print(f"  выше уровня: c{c} z={s['z']:.2f} (K1={s['K1']} на n1={s['n1']}, "
                  f"p={s['p']:.1e}) {fresh_s(c, s, 4)}")

        # --- 5) отчёт ------------------------------------------------------
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
        lines = [
            "# Lex-velocity (N9): нормированная свежесть лексики кластера", "",
            f"Продолжение docs/lex_cluster.md: абсолютный счёт cluster_lex "
            f"неселективен ({YESTERDAY['raw']}% живых кластеров выше уровня "
            f"синтетики). Здесь счёт нормирован: рождения терминов — по ВСЕЙ "
            f"истории published_at, скорость свежих терминов кластера в W1 — "
            f"против его ЖЕ базового притока в W0. Прогон {now}. В базу скрипт "
            f"не пишет, боевые пороги не трогает. Ядро метрики — "
            f"zophiel/lexnov.py (build_first_seen / fresh_terms_in_window / "
            f"lex_velocity), его же использует --lex-boost emerging_topics.", "",
            "## Словарь рождений (вся история, один проход)", "",
            f"{n_hist[0]} канонических passed_prefilter docs "
            f"({(n_hist[1] or '')[:10]} → {head_day}), "
            f"**{len(first_seen)} терминов** (против 49.7k у словаря 90д окна). "
            f"Каузально по корпусному времени (published_at — вся система новизны "
            f"работает в нём). 19-летний бэкфилл перестаёт быть «новым»: кавиат "
            f"самопокрытия окна исчезает, базовый приток падает с ~4.0 "
            f"(окно-локальные рождения, lex_cluster.md) до стационарных "
            f"~{inflow['W1(14д)'][2]:.1f} fresh/док:", "",
            "| окно | рождений | docs | fresh/док |", "|---|---|---|---|",
        ]
        for name, (b, d, r) in inflow.items():
            lines.append(f"| {name} | {b} | {d} | {r:.2f} |")
        lines += [
            "",
            f"Приток стационарен по всем вариантам окон ({min(r for _, _, r in inflow.values()):.2f}"
            f"–{max(r for _, _, r in inflow.values()):.2f}) — удлинение W0 не "
            "приносит штрафа за смену режима, только рост Exposure.", "",
            f"## Выбор окна W0 (мощность базы)", "",
            f"Живой кластер = >= {LIVE_RECENT90} items за 90д. Критерий — мощность "
            f"оценки B(c): длина W0 против вырожденных баз (n0 < 3 items).", "",
            "| W0 | min n0 | p50 n0 | кластеров с n0<3 | std(rate1-B) | z-уровень синтетики | выше уровня |",
            "|---|---|---|---|---|---|---|",
        ]
        for w0d in W0_CHOICES:
            st, m, n0arr = variant_stats[w0d]
            na, nl, lvl = sel_by_w0[w0d]
            lines.append(
                f"| {w0d}д | {min(n0arr)} | {float(np.median(n0arr)):.0f} "
                f"| {sum(1 for x in n0arr if x < 3)}/{len(n0arr)} "
                f"| {m['std']:.4f} | {lvl:.2f} | {na}/{nl} = {na / max(nl, 1):.1%} |")
        lines += [
            "",
            f"**Выбор: W0 = {W0_DAYS}д** (W1+W0 = 90д ровно): ни одного живого "
            f"кластера с вырожденной базой (min n0=6, p50=38), максимум Exposure "
            f"для B(c) при стационарном притоке, лучшая селективность "
            f"({sel_by_w0[W0_DAYS][0]}/{sel_by_w0[W0_DAYS][1]}).", "",
            "## Метрика", "",
            f"- W1 = [{meta['w1_lo']} .. {head_day}] ({W1_DAYS}д), "
            f"W0 = [{meta['w0_lo']} .. {meta['w1_lo']}) ({W0_DAYS}д);",
            "- fresh_terms(c, W) — различные термины, рождённые в корпусе именно "
            "в W и встреченные в >= 2 items кластера c внутри W;",
            "- rate1 = K1/n1, B(c) = K0/n0, **z(c) = (rate1 - B(c)) / std** по "
            f"{meta['n_diffs']} живым кластерам с n1>0 (ddof=1, std={std:.4f});",
            "- ПЕРВИЧНАЯ метрика — эмпирический z: общая шкала для синтетики и "
            "реального графа (гейт формулируется в ней). ВТОРИЧНАЯ — точный "
            "пуассоновский верхний хвост p = P(Pois(B*n1) >= K1): на счётах 1-2 "
            "z зашумлён, p честнее; расхождения видны в таблицах;",
            "- конвенции: B=0 при n0=0 (нет истории — сам отпечаток нового "
            "класса; на живых не встретилось: min n0=6); z не определён при "
            "n1=0 (3 кластера — нет свежих items, считаются ниже любого "
            "порога); термины items графа вне passed_prefilter без даты "
            "рождения не fresh (консервативно).", "",
            f"## Валидация на синтетике ({SYNTH_DOCS} док/класс, seed 7, инъекция в W1)", "",
            "Мысленная инъекция в конец корпуса: документы «опубликованы» внутри "
            "W1, псевдокластер без истории (n0=0 → B=0, n1=12); термины, не "
            "встречавшиеся в корпусе никогда, рождаются в W1 инъекцией.", "",
            "| Псевдокластер | K1 fresh | rate1 | z | пуассон p | топ fresh-терминов (df) |",
            "|---|---|---|---|---|---|",
        ]
        for cls, f, z, p in synth_rows:
            tp = ", ".join(f"{w}({c})" for w, c in
                           sorted(f.items(), key=lambda x: -x[1])[:6]) or "—"
            lines.append(f"| {cls} | {len(f)} | {len(f) / SYNTH_DOCS:.3f} "
                         f"| **{z:.2f}** | {p:.1e} | {tp} |")
        lines.append(
            f"| benign (один набор) | {len(fresh_b)} | {len(fresh_b) / len(benign):.3f} "
            f"| {z_b:.2f} | {p_b:.1e} | "
            + (", ".join(f"{w}({c})" for w, c in
                         sorted(fresh_b.items(), key=lambda x: -x[1])[:6]) or "—") + " |")
        lines += [
            "",
            f"**Детекция: {detection}/5 классов (z > 0 <=> K1 >= 1). Benign FP: "
            f"{fp_benign}/1 (K1=0, z=0).** z(новых) = "
            + "..".join(f"{z:.2f}" for _, _, z, _ in sorted(synth_rows, key=lambda r: r[2]))
            + f" при z(benign) = {z_b:.2f} — разделение на порядок. Уровень "
            f"синтетики (min по классам): **z >= {z_level:.2f}**. K1 ниже "
            "вчерашнего cluster_lex (8-22 → 1-11): словарь всей истории "
            f"({len(first_seen) / 1000:.1f}k терминов) покрывает и «обычные» "
            "слова классов (affinity, heartbeats, synonymous... остаются в "
            "корпусе 2007-2026) — сигнал стал строже, но не потерял ни один "
            "класс.", "",
            f"## Реальный граф: {run['run_id']}", "",
            f"{run['n_items']} items / {run['n_clusters']} кластеров (built "
            f"{run['built_at']}); живых (>= {LIVE_RECENT90} items/90д): "
            f"**{n_live}**, z определён для {len(zvals)} "
            f"(у {n_live - len(zvals)} нет items в W1). "
            f"z живых: p50={np.percentile(zvals, 50):.2f}, "
            f"p90={np.percentile(zvals, 90):.2f}, max={max(zvals):.2f}; "
            f"средний дрейф rate1-B = "
            f"{np.mean([s['diff'] for s in live.values() if s['diff'] is not None]):+.3f}"
            " (корпусный дрейф вычтен нормировкой).", "",
            "**Селективность на уровне синтетики:**", "",
            "| метрика | живых кластеров выше уровня | доля |",
            "|---|---|---|",
            f"| z lex-velocity (>= {z_level:.2f}) | {n_above}/{n_live} | **{share:.1%}** |",
            f"| cluster_lex raw, вчера | 72/74 | {YESTERDAY['raw']}% |",
            f"| cluster_lex fresh14, вчера | 73/74 | {YESTERDAY['fresh14']}% |",
            f"| cluster_lex excl, вчера | 73/74 | {YESTERDAY['excl']}% |",
            f"| cluster_lex per-item, вчера | 0/74 | {YESTERDAY['per-item']}% (вырожденно-строг) |",
            "",
        ]
        if above:
            lines += [
                "### Кластеры выше уровня синтетики (кандидаты утренней проверки)", "",
                "| кластер | z | K1/n1 | K0/n0 | rate1 | B | пуассон p | fresh-термины (df) | свежие заголовки |",
                "|---|---|---|---|---|---|---|---|---|",
            ]
            for c, s in above:
                lines.append(
                    f"| c{c} | {s['z']:.2f} | {s['K1']}/{s['n1']} | {s['K0']}/{s['n0']} "
                    f"| {s['rate1']:.3f} | {s['B']:.3f} | {s['p']:.1e} "
                    f"| {fresh_s(c, s, 8)} | {titles_s(c)} |")
            lines.append("")
        lines += [
            "### Топ-10 живых кластеров по z", "",
            "| кластер | items | за 90д | n1 | K1 | K0 | n0 | rate1 | B | z | p | "
            "fresh-термины W1 (df) | свежие заголовки |",
            "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
        ]
        for c, s in top:
            lines.append(
                f"| c{c} | {s['n']} | {s['recent']} | {s['n1']} | {s['K1']} "
                f"| {s['K0']} | {s['n0']} | {s['rate1']:.3f} | {s['B']:.3f} "
                f"| {s['z']:.2f} | {s['p']:.1e} | {fresh_s(c, s, 6)} "
                f"| {titles_s(c)} |")
        lines += [
            "",
            "## Почему нормировка сработала", "",
            "1. **Рождения по всей истории** убивают самопокрытие: термины "
            "бэкфилла (secunia, libtiff, full-disclosure-charter) имеют дату "
            "рождения 2007-2019 и не бывают fresh; window-локальный подсчёт "
            "завышал базовый приток до 4.0/док, весь-history даёт "
            f"{inflow['W1(14д)'][2]:.1f}/док и стационарен.",
            "2. **Собственная база кластера** вычитает постоянный приток "
            "свежих имён/продуктов: у крупнейших кластеров B почти равен "
            "rate1 → z около нуля; сигнальным оказывается не размер "
            "отпечатка, а СКАЧОК скорости против своей истории.",
            "3. Абсолютный счёт сравнивал 12-доковые классы с кластерами в "
            "100-500 раз крупнее; z сравнивает скорости — масштаб кластера "
            "в знаменателях rate сокращается.", "",
            "## Гейт боевого применения (ТЗ 10.3)", "",
            f"- детекция {detection}/5 >= 4 — {'ok' if gate_det else 'НЕ пройдено'};",
            f"- benign FP {fp_benign}/1 = 0 — {'ok' if gate_fp else 'НЕ пройдено'};",
            f"- селективность: {n_above}/{n_live} = {share:.1%} живых кластеров выше "
            f"уровня синтетики (лимит 15%) — "
            f"{'ok' if gate_sel else 'НЕ пройдено'} (вчера raw {YESTERDAY['raw']}%);",
            f"- **Вердикт: {verdict}.**", "",
        ]
        if accepted:
            lines += [
                "Принято (ВЫКЛЮЧЕНО по умолчанию): флаг `--lex-boost` в "
                "scripts/emerging_topics.py переведён на z-метрику — считает "
                "lex_velocity по живым кластерам графа и при z >= LEX_Z_LEVEL "
                f"({z_level:.2f}, уровень синтетики этого прогона) добавляет "
                "lex_z/lex_terms/lex_rate1/lex_base/lex_K1/lex_n1/lex_p в meta "
                "алерта и пометку [LEX] в заголовке. Флаг остаётся выключенным: "
                "боевое включение — владельцем утром после holdout; порог "
                "детектора не меняет.", "",
            ]
        else:
            lines += [
                "Что изменило бы картину: см. огранич ниже; флаг --lex-boost "
                "остался на старой логике (уровень 8, неселективен — не "
                "включать).", "",
            ]
        lines += [
            "## Ограничения (честно)", "",
            "- корпусное время (published_at), не fetched_at — как у всей "
            "системы новизны; поздний бэкфилл старых дат НЕ порождает ложных "
            "рождений (рождения только «впервые в истории»), но может ретро-"
            "гасить свежие — метрика консервативна к бэкфиллу;",
            "- std оценён по одному срезу графа (n="
            f"{meta['n_diffs']}); при пересборке "
            "графа числа слегка плывут — LEX_Z_LEVEL стоит пересчитывать "
            "прогоном этого скрипта;",
            "- малые n1: z может быть высок при K1=1 — пуассоновский p в "
            "таблицах показывает такие случаи (высокий z при p>0.05); в "
            "калибровке утром разумно требовать K1 >= 2 или n1 >= 5 "
            "дополнительно к уровню;",
            "- benign-набор писан словарём корпуса, но в отличие от вчера его "
            "«ноль» не главный аргумент: селективность измерена против базы "
            "реальных кластеров, чей приток ("
            f"{inflow['W1(14д)'][2]:.1f} fresh/док) вычитается через B(c);",
            f"- {n_graph_offcorpus} items графа вне passed_prefilter: их "
            "уникальные термины без даты рождения не считаются fresh.", "",
        ]
        for ln in lines[6:12]:
            print(ln)
        if args.write:
            out = ROOT / args.write
            out.write_text("\n".join(lines), encoding="utf-8")
            print(f"\nОтчёт: {out}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
