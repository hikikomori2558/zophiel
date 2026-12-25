#!/usr/bin/env python3
"""Кластерный lex-сигнал (N7, направление из N1): повторяющиеся OOV-термины кластера.

Гипотеза (docs/synthetic_injection.md Часть 3): лексическая новизна ОТДЕЛЬНОГО
документа новые концепты не отделяет (detection 35% при FP 17% — гейт 50%/10%
не пройден), но устойчивый отпечаток нового КЛАССА — OOV-термины, повторяющиеся
в >= 2 документах набора: они есть у всех 5 синтетических классов и ни у одного
benign. Здесь сигнал переносится на уровень кластеров реального графа.

Метрики кластера (словарь корпуса = тот же build_vocab 90д, zophiel/lexnov.py):
  repeated_oov       — OOV-термины с document-frequency >= 2 внутри кластера;
  cluster_lex        = len(repeated_oov) — сырой размер отпечатка;
  cluster_lex_item   = cluster_lex / n_items — нормализация на размер;
  cluster_lex_log    = log1p(cluster_lex);
  cluster_lex_fresh  — термины df>=2 в кластере, впервые появившиеся в корпусе
                       окна за последние 14д (честная семантика «завтрашний
                       документ увидит их OOV», без кавиата самопокрытия);
  cluster_lex_excl   — из fresh: дополнительно почти все вхождения в окне лежат
                       в самом кластере (df вне кластера <= 1) — «словарь темы
                       рождается ЗДЕСЬ».

ВАЛИДАЦИЯ на синтетике: те же NOVEL_CLASSES/BENIGN_DOCS/SLOTS, что в
scripts/synthetic_injection.py (импорт, не копия), те же seed и порядок
генерации (12 документов на класс); класс = псевдокластер. Ожидание:
cluster_lex >= 1 у всех 5 классов, у benign-набора — 0.

КАВИАТ самопокрытия: build_vocab включает ВСЕ канонические passed_prefilter
items 90д окна — в том числе членов живых кластеров, поэтому сырой repeated OOV
кластера приходит только из его items старше окна (19-летний бэкфилл). Отдельно
измеряется базовый приток свежей лексики корпуса (fresh-терминов/док за 14д) —
с ним сравниваются кластерные速率: синтетический benign (0/док) на порядки
чище реального корпуса, что и объясняет итоговую неселективность.

В БД ничего не пишет; боевые пороги и алерты не трогает (флаг --lex-boost в
emerging_topics.py по умолчанию выключен, включение — только через holdout-гейт
ТЗ 10.3 после утренней проверки владельцем).

  python scripts/lex_cluster_signal.py [--write docs/lex_cluster.md]
"""

import argparse
import random
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

import numpy as np

from common import ROOT  # noqa: F401

from synthetic_injection import BENIGN_DOCS, NOVEL_CLASSES, fill

FRESH_DAYS = 14          # окно «новорождённости» термина
LIVE_RECENT90 = 5        # «живой» кластер: >= 5 items за последние 90 дней


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", help="путь md-отчёта (docs/lex_cluster.md)")
    args = ap.parse_args()

    from zophiel.db import connect
    from zophiel.lexnov import build_vocab, repeated_oov_terms, tokenize

    conn = connect()
    try:
        t0 = time.time()

        # --- 0) последний основной граф -----------------------------------
        run = conn.execute(
            """SELECT run_id, built_at, n_items, n_clusters FROM graph_runs
               WHERE json_extract(params, '$.period') IS NULL
               ORDER BY built_at DESC LIMIT 1""").fetchone()
        emul = conn.execute(
            """SELECT run_id FROM graph_runs
               WHERE json_extract(params, '$.period') IS NULL
               ORDER BY n_items DESC, built_at DESC LIMIT 1""").fetchone()["run_id"]
        diverges = emul != run["run_id"]
        print(f"граф: {run['run_id']} ({run['n_items']} items, {run['n_clusters']} "
              f"кластеров, built {run['built_at']}); выбор emerging_topics: {emul}"
              + ("  (!) расходится" if diverges else ""))

        # --- 1) словарь корпуса + df окна + первое появление терминов -----
        vocab = build_vocab(conn, 90)
        since = vocab.since
        wdf = Counter()                   # термин -> df в окне корпуса
        first_seen = {}                   # термин -> дата первого появления в окне
        max_date = ""
        for r in conn.execute(
                """SELECT published_at, title, body FROM items
                   WHERE is_duplicate = 0 AND passed_prefilter = 1
                     AND published_at >= ? ORDER BY published_at, id""", (since,)):
            d = r["published_at"]
            max_date = max(max_date, d)
            for w in set(tokenize((r["title"] or "") + "\n" + (r["body"] or ""))):
                wdf[w] += 1
                if w not in first_seen:
                    first_seen[w] = d
        fresh_cut = (datetime.strptime(max_date[:10], "%Y-%m-%d") - timedelta(days=FRESH_DAYS)) \
            .strftime("%Y-%m-%d")
        n_fresh_corpus = sum(1 for d in first_seen.values() if d >= fresh_cut)
        n_docs14 = conn.execute(
            "SELECT COUNT(*) FROM items WHERE is_duplicate=0 AND passed_prefilter=1 "
            "AND published_at >= ?", (fresh_cut,)).fetchone()[0]
        inflow = n_fresh_corpus / max(n_docs14, 1)
        print(f"словарь: {vocab.n_docs} docs / {len(vocab.unigrams)} unigram; "
              f"голова окна {max_date[:10]}; новорождённых (<{FRESH_DAYS}д) терминов "
              f"корпуса: {n_fresh_corpus} на {n_docs14} docs = {inflow:.1f} fresh/док")

        # --- 2) ВАЛИДАЦИЯ на синтетике ------------------------------------
        rnd = random.Random(7)              # тот же seed/порядок, что в Части 3
        synth = {}
        for cls, docs_tpl in NOVEL_CLASSES.items():
            docs, made = [], 0
            while made < 12:
                for d in docs_tpl:
                    if made >= 12:
                        break
                    docs.append(fill(d, rnd))
                    made += 1
            synth[cls] = docs
        benign = [fill(d, rnd) for d in BENIGN_DOCS]

        synth_rows = []
        for cls, docs in synth.items():
            rep = repeated_oov_terms(docs, vocab)
            synth_rows.append((cls, len(docs), len(rep), rep))
        rep_b = repeated_oov_terms(benign, vocab)
        detection = sum(1 for _, _, n, _ in synth_rows if n >= 1)
        fp_benign = 1 if rep_b else 0
        level = min(n for _, _, n, _ in synth_rows)
        level_item = min(n / nd for _, nd, n, _ in synth_rows)
        print(f"\nсинтетика: detection {detection}/5 классов (cluster_lex >= 1); "
              f"benign FP {fp_benign}/1 ({len(rep_b)} терминов); "
              f"уровень синтетики: cluster_lex >= {level} (per-item >= {level_item:.3f})")
        for cls, nd, n, rep in synth_rows:
            top = ", ".join(f"{w}({c})" for w, c in
                            sorted(rep.items(), key=lambda x: -x[1])[:6]) or "—"
            print(f"  {cls:22s} cluster_lex={n:3d}  {top}")

        # --- 3) реальные кластеры -----------------------------------------
        rows = conn.execute(
            f"""SELECT gc.cluster, i.id, i.title, i.body, i.published_at
                FROM graph_clusters gc JOIN items i ON i.id = gc.item_id
                WHERE gc.run_id = '{run['run_id']}'""").fetchall()
        by_cluster = defaultdict(list)
        for r in rows:
            by_cluster[r["cluster"]].append(r)
        print(f"\nкластеров: {len(by_cluster)}; токенизация {len(rows)} items...")

        clusters = []
        for c, items in by_cluster.items():
            df = Counter()
            for r in items:
                for w in set(tokenize((r["title"] or "") + "\n" + (r["body"] or ""))):
                    df[w] += 1
            rep = {w: n for w, n in df.items() if n >= 2 and w not in vocab.unigrams}
            n_recent = sum(1 for r in items if (r["published_at"] or "") >= since)
            fresh = {w: n for w, n in df.items()
                     if n >= 2 and first_seen.get(w, "9999") >= fresh_cut}
            excl = {w: n for w, n in fresh.items() if wdf[w] - n <= 1}
            clusters.append({
                "cluster": c, "n": len(items), "recent90": n_recent,
                "lex": len(rep), "lex_item": len(rep) / max(len(items), 1),
                "lex_log": float(np.log1p(len(rep))),
                "fresh": len(fresh), "excl": len(excl),
                "fresh_rate": len(fresh) / max(n_recent, 1),
                "rep": rep, "fresh_terms": fresh,
                "titles": [r["title"] or "" for r in
                           sorted(items, key=lambda r: r["published_at"] or "")[-3:]],
            })
        print(f"готово ({time.time() - t0:.0f}с)")

        live = [c for c in clusters if c["recent90"] >= LIVE_RECENT90]
        arr = np.array([c["lex"] for c in live])
        arr_f = np.array([c["fresh"] for c in live])
        arr_e = np.array([c["excl"] for c in live])

        def share(a, lvl):
            return int((a >= lvl).sum()), (a >= lvl).sum() / max(len(a), 1)

        n_raw, s_raw = share(arr, level)
        n_item, s_item = share(np.array([c["lex_item"] for c in live]), level_item)
        n_fresh, s_fresh = share(arr_f, level)
        n_excl, s_excl = share(arr_e, level)
        print(f"живых кластеров (>= {LIVE_RECENT90} items за 90д): {len(live)} из {len(clusters)}")
        print(f"cluster_lex: p50={np.percentile(arr, 50):.0f} p90={np.percentile(arr, 90):.0f} "
              f"max={arr.max():.0f}")
        print(f"селективность на уровне синтетики ({level}): raw {n_raw} ({s_raw:.1%}) | "
              f"per-item {n_item} ({s_item:.1%}) | fresh14 {n_fresh} ({s_fresh:.1%}) | "
              f"fresh+excl {n_excl} ({s_excl:.1%})")

        top = sorted(live, key=lambda c: -c["lex"])[:10]

        # --- 4) гейт для боевого применения (ТЗ 10.3) ----------------------
        gate_synth = detection == 5 and fp_benign == 0
        gate_select = s_raw < 0.05
        accepted = gate_synth and gate_select
        verdict = ("КОНДИДАТ ПРИНЯТ К УТРЕННЕЙ ПРОВЕРКЕ ВЛАДЕЛЬЦЕМ" if accepted else
                   "гейт НЕ пройден — кандидат НЕ принят: "
                   + ("синтетика не даёт 5/5 при benign 0" if not gate_synth else
                      f"селективность на реальном графе не достигнута: {s_raw:.1%} живых "
                      f"кластеров выше уровня синтетики (нужно < 5%); fresh/excl-варианты "
                      f"столь же неселективны ({s_fresh:.1%}/{s_excl:.1%}) — реальный базовый "
                      f"приток свежей лексики ({inflow:.1f} fresh/док) на порядок выше "
                      "синтетического benign-ноля"))
        print(f"\nГЕЙТ: синтетика {'5/5 + benign 0 — ok' if gate_synth else 'НЕ пройдена'}; "
              f"селективность raw {s_raw:.1%} < 5% — {'да' if gate_select else 'НЕТ'}\n"
              f"ВЕРДИКТ: {verdict}")

        # --- 5) отчёт ------------------------------------------------------
        lines = [
            "# Кластерный lex-сигнал (N7: повторяющиеся OOV-термины кластера)", "",
            f"Сигнал из docs/synthetic_injection.md Часть 3: документный novelty_lex "
            f"новые концепты не отделяет (35% @ FP 17%), но повторные OOV-термины "
            f"набора документов — отпечаток нового класса. Здесь: классы синтетики = "
            f"псевдокластеры, затем та же метрика на кластерах реального графа. "
            f"Прогон {datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%MZ')}. "
            f"В базу скрипт не пишет.",
            "",
            f"Словарь корпуса: {vocab.n_docs} docs / {len(vocab.unigrams)} unigram "
            f"(90д окно с {since}, zophiel/lexnov.build_vocab — тот же, что у "
            f"items.novelty_lex).", "",
            "## Валидация на синтетике (12 док/класс, seed 7, как в Части 3)", "",
            "| Псевдокластер | n docs | cluster_lex | топ повторных OOV-терминов |",
            "|---|---|---|---|",
        ]
        for cls, nd, n, rep in synth_rows:
            top_s = ", ".join(f"{w}({c})" for w, c in
                              sorted(rep.items(), key=lambda x: -x[1])[:6]) or "—"
            lines.append(f"| {cls} | {nd} | {n} | {top_s} |")
        lines += [
            f"| benign (один набор) | {len(benign)} | {len(rep_b)} | "
            + (", ".join(f"{w}({c})" for w, c in sorted(rep_b.items(), key=lambda x: -x[1])[:6])
               or "—") + " |",
            "",
            f"**Detection: {detection}/5 классов (cluster_lex >= 1). "
            f"FP: {fp_benign}/1 benign-набор.**",
            f"Уровень синтетики (минимум по классам): cluster_lex >= **{level}** "
            f"(per-item >= {level_item:.3f}).", "",
            f"## Реальный граф: прогон {run['run_id']}", "",
            f"{run['n_items']} items / {run['n_clusters']} кластеров (built "
            f"{run['built_at']}). «Живой» кластер = >= {LIVE_RECENT90} items за 90д "
            f"окно: **{len(live)} из {len(clusters)}**. Выбор графа — последний по "
            f"built_at (как alert_quality.py); emerging_topics.py сейчас выбирает по "
            f"n_items DESC (={emul}"
            + (" — расхождение стоит унифицировать владельцу)" if diverges else ")"),
            "",
            f"cluster_lex живых кластеров: p50={np.percentile(arr, 50):.0f}, "
            f"p90={np.percentile(arr, 90):.0f}, max={arr.max():.0f}; freshborn: "
            f"p50={np.percentile(arr_f, 50):.0f}, p90={np.percentile(arr_f, 90):.0f}.",
            "",
            f"**Селективность на уровне синтетики ({level}):**", "",
            "| вариант метрики | живых кластеров выше уровня | доля |",
            "|---|---|---|",
            f"| cluster_lex (сырой) | {n_raw}/{len(live)} | {s_raw:.1%} |",
            f"| cluster_lex per-item (>= {level_item:.3f}) | {n_item}/{len(live)} | {s_item:.1%} |",
            f"| cluster_lex_fresh (рождённые <{FRESH_DAYS}д) | {n_fresh}/{len(live)} | {s_fresh:.1%} |",
            f"| cluster_lex_excl (fresh + сконцентрирован в кластере) | {n_excl}/{len(live)} | {s_excl:.1%} |",
            "",
            "### Топ-10 живых кластеров по cluster_lex", "",
            "| кластер | items | за 90д | cluster_lex | per-item | freshborn | fresh/док | "
            "топ повторных OOV-терминов (df) | свежие заголовки |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for c in top:
            rep_s = ", ".join(f"{w}({n})" for w, n in
                              sorted(c["rep"].items(), key=lambda x: -x[1])[:8]) or "—"
            titles = "; ".join(t[:55] for t in c["titles"] if t)
            lines.append(
                f"| c{c['cluster']} | {c['n']} | {c['recent90']} | {c['lex']} "
                f"| {c['lex_item']:.3f} | {c['fresh']} | {c['fresh_rate']:.1f} "
                f"| {rep_s} | {titles} |")
        lines += [
            "",
            f"### Диагностика freshborn (рождение словаря)", "",
            f"cluster_lex_freshborn = термины с df >= 2 в кластере, впервые "
            f"появившиеся в корпусе окна за последние {FRESH_DAYS}д (голова окна "
            f"{max_date[:10]}); excl-вариант дополнительно требует, чтобы почти все "
            f"вхождения термина в окне лежали в самом кластере. Всего новорождённых "
            f"терминов корпуса: {n_fresh_corpus} на {n_docs14} документов = "
            f"**базовый приток {inflow:.1f} fresh/док**.", "",
            "| кластер | items | за 90д | freshborn | fresh/док | топ новорождённых терминов (df) |",
            "|---|---|---|---|---|---|",
        ]
        for c in sorted(live, key=lambda c: -c["fresh"])[:5]:
            fr = ", ".join(f"{w}({n})" for w, n in
                           sorted(c["fresh_terms"].items(), key=lambda x: -x[1])[:8]) or "—"
            lines.append(f"| c{c['cluster']} | {c['n']} | {c['recent90']} | {c['fresh']} "
                         f"| {c['fresh_rate']:.1f} | {fr} |")
        lines += [
            "",
            "## Почему синтетика 5/5 не переносится на реальный граф", "",
            "1. **Кавиат самопокрытия.** build_vocab включает все канонические "
            "passed_prefilter items 90д окна — в том числе членов живых кластеров, "
            "поэтому сырой repeated OOV кластера приходит только из его items старше "
            "окна (19-летний бэкфилл: secunia, libtiff, full-disclosure-charter...). "
            "Кластеры в 100-500 раз крупнее 12-доковых синтетических классов — "
            "абсолютный счёт терминов несопоставим (p50 = 152 против уровня 8).",
            f"2. **Базовый приток.** Реальный корпус получает ~{inflow:.1f} новых "
            f"терминов/док (имена, продукты, casual-лексика HN-источников); "
            f"синтетический benign-набор написан словарём корпуса и даёт 0/док — "
            f"он занижает базу на порядки, поэтому «fresh»-варианты столь же "
            f"неселективны ({s_fresh:.1%}). Даже excl-ограничение не спасает: "
            f"у больших кластеров достаточно собственных редких слов.",
            f"3. Что осталось бы честным кандидатом: сравнение fresh-СКОРОСТИ кластера "
            f"с базой корпуса (z-score к {inflow:.1f}/док), а не абсолютный счёт — но это "
            "уже новая калибровка, требующая holdout-гейта ТЗ 10.3 и утреннего "
            "решения владельца. Ночью боевые пороги не менялись.",
            "",
            "## Гейт боевого применения (ТЗ 10.3)", "",
            f"- синтетика: detection {detection}/5 при benign FP {fp_benign}/1 — "
            f"{'ok' if gate_synth else 'НЕ пройдено'};",
            f"- селективность на реальном графе: raw {s_raw:.1%} (нужно < 5%) — "
            f"{'ok' if gate_select else 'НЕ пройдено'} (fresh {s_fresh:.1%}, "
            f"excl {s_excl:.1%}, per-item {s_item:.1%} вырожденно-строг);",
            f"- **Вердикт: {verdict}.**",
            "",
            "Подготовлено (выключено по умолчанию): флаг `--lex-boost` в "
            "scripts/emerging_topics.py — добавляет cluster_lex / lex_terms / "
            "freshborn в meta алерта и пометку `[LEX]` в заголовке при превышении "
            "уровня синтетики. Текущий уровень (>= 8) на реальном графе неселективен "
            "(см. выше) — включение флага без перекалибровки запрещено гейтом; "
            "сначала утренняя проверка владельцем и holdout.",
            "",
        ]
        for ln in lines[28:38]:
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
