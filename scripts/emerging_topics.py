#!/usr/bin/env python3
"""Детектор формирующихся тем: растущие кластеры графа -> alerts (ТЗ 3.7.3/3.7.4).

Два типа сигнала (по фактическим метрикам корпуса):
  young — кластер-новичок: >= 25% items моложе 90 дней, рост >= x1.3, размер >= 15,
          >= 5 items за последний месяц («тема родилась и набирает массу»);
  surge — всплеск зрелого кластера: рост >= x1.8 при объёме >= 8/мес и размере >= 30
          (momentum по ТЗ 3.7.2/3.7.3 на уровне кластера — «известная тема резко
          набирает внимание»).

Общий фильтр эха: средняя новизна items кластера >= 0.6*p50 корпуса — рост из
перепечаток одного материала не считается (ТЗ 3.7.3, «новизна не затухает»).

Алерты пишутся в alerts с человеко-читаемым обоснованием (ТЗ 3.7.4), дедуп по subject
за 14 дней. Работает без LLM.

ЭКСПЕРИМЕНТАЛЬНЫЙ флаг --lex-boost (по умолчанию ВЫКЛЮЧЕН, включение — только через
holdout-гейт ТЗ 10.3 после утренней проверки владельцем): добавляет в meta алерта
z lex-velocity (нормированная скорость свежих терминов кластера в последние 14д
против ЕГО базового притока за предыдущие 76д, рождения терминов — по всей
истории корпуса; zophiel/lexnov.lex_velocity, калибровка docs/lex_velocity.md)
и пометку [LEX] в заголовке при z >= LEX_Z_LEVEL. Пороги детектора НЕ меняет.
"""

import argparse
import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import numpy as np

from common import ROOT  # noqa: F401

from zophiel.collector.base import utcnow
from zophiel.db import connect, init_db
from zophiel.lexnov import lex_velocity

# Уровень синтетики из docs/lex_velocity.md (z lex-velocity, прогон
# 2026-09-30T22:24Z): min z по 5 классам = 1.09; детекция 5/5, benign FP 0,
# селективность 2.7% живых кластеров (против 97.3% у абсолютного счёта
# docs/lex_cluster.md) — гейт ТЗ 10.3 (>=4/5, FP 0, <=15%) ПРОЙДЕН, кандидат
# принят к утренней проверке. Флаг по умолчанию ВЫКЛЮЧЕН: боевое включение —
# только владельцем после holdout; при пересборке графа уровень пересчитывать
# прогоном scripts/lex_velocity.py.
LEX_Z_LEVEL = 1.09


def _slug(terms: str) -> str:
    """Стабильный идентификатор темы по её терминам — переживает перенумерацию
    кластеров при пересборке графа (план п.4)."""
    import re as _re

    words = _re.findall(r"[a-z0-9]+", terms.lower())[:4]
    return "-".join(words) if words else "x"


def _corroboration(conn, item_ids):
    """Fusion-минимум (план п.2): независимые телеметрические подтверждения кластера —
    сколько упомянутых в нём CVE в KEV и сколько с EPSS >= 0.5."""
    kev_cves, epss_cves = set(), set()
    for i in range(0, len(item_ids), 900):
        chunk = item_ids[i:i + 900]
        ph = ",".join("?" * len(chunk))
        kev_cves.update(
            r[0] for r in conn.execute(
                f"SELECT DISTINCT cve FROM enrichment WHERE kev = 1 AND cve != '' "
                f"AND item_id IN ({ph})", chunk)
        )
        epss_cves.update(
            r[0] for r in conn.execute(
                f"SELECT DISTINCT cve FROM enrichment WHERE epss >= 0.5 AND cve != '' "
                f"AND item_id IN ({ph})", chunk)
        )
    return kev_cves, epss_cves


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--min-size", type=int, default=15)
    ap.add_argument("--min-last-month", type=int, default=5)
    ap.add_argument("--growth-young", type=float, default=1.3)
    ap.add_argument("--growth-surge", type=float, default=1.8)
    ap.add_argument("--young-share", type=float, default=0.25)
    ap.add_argument("--novelty-floor", type=float, default=0.6,
                    help="доля от p50 новизны корпуса, ниже которой кластер считается эхом")
    ap.add_argument("--lex-boost", action="store_true",
                    help="ЭКСПЕРИМЕНТ, по умолчанию выключен: добавить z lex-velocity"
                         "(lex_z/lex_terms/lex_p) в meta алерта и пометку [LEX] в "
                         "заголовке при lex_z >= LEX_Z_LEVEL (см. docs/lex_velocity.md;"
                         " пороги детектора не меняет)")
    args = ap.parse_args()

    init_db()
    conn = connect()
    try:
        run = conn.execute(
            "SELECT run_id, built_at, params FROM graph_runs "
            "WHERE json_extract(params, '$.period') IS NULL "
            "ORDER BY built_at DESC LIMIT 1"
        ).fetchone()
        if not run:
            print("Нет прогонов graph_clusters — сначала запусти graph_clusters.py")
            return 1
        run_id = run["run_id"]

        # --lex-boost (эксперимент, off по умолчанию): рождения терминов по всей
        # истории + z по живым кластерам считаются только при включённом флаге
        # (после by_cluster); без него путь исполнения идентичен прежнему
        # (body не подгружается, словарь не строится)
        lex_stats = lex_meta = None

        body_col = ", i.body" if args.lex_boost else ""
        rows = conn.execute(
            f"""SELECT gc.cluster, i.id, i.title, i.published_at, i.novelty{body_col}
                FROM graph_clusters gc JOIN items i ON i.id = gc.item_id
                WHERE gc.run_id = ? AND i.is_duplicate = 0""",
            (run_id,),
        ).fetchall()
        by_cluster = defaultdict(list)
        for r in rows:
            by_cluster[r["cluster"]].append(r)

        if args.lex_boost:  # z lex-velocity по живым кластерам (docs/lex_velocity.md)
            c_items = {c: [(r["published_at"] or "",
                            (r["title"] or "") + "\n" + (r["body"] or "")) for r in items]
                       for c, items in by_cluster.items()}
            lex_stats, lex_meta = lex_velocity(conn, c_items)
            print(f"--lex-boost: lex-velocity по {lex_meta['n_live']} живым кластерам "
                  f"(std={lex_meta['std']:.4f}, W1 с {lex_meta['w1_lo']}); "
                  f"[LEX] при lex_z >= {LEX_Z_LEVEL} (уровень синтетики, "
                  "docs/lex_velocity.md)")

        novs = np.array([r["novelty"] for r in rows if r["novelty"] is not None])
        nov_p50 = float(np.percentile(novs, 50)) if len(novs) else 0.0
        corpus_max = max((r["published_at"] or "" for r in rows), default="")
        now_day = corpus_max[:10] or utcnow()[:10]

        # термины кластеров: частотные слова заголовков (просто и без sklearn)
        import re

        stop = set("the a an of to in on for and or with new how why what is are be via using "
                   "from at as your you my our it its this that by not can will day days ask show "
                   "hn tell best use make built building got after before more most less than "
                   "was were has have had been about into out up down over under again".split())

        two_prev = []
        y, m = int(now_day[:4]), int(now_day[5:7])
        for _ in range(3):
            y, m = (y - 1, 12) if m == 1 else (y, m - 1)
            two_prev.append(f"{y:04d}-{m:02d}")
        last_month = now_day[:7]
        recent90 = (datetime.strptime(now_day, "%Y-%m-%d") - timedelta(days=90)).strftime("%Y-%m-%d")

        candidates = []
        for c, items in by_cluster.items():
            if len(items) < args.min_size:
                continue
            dates = [r["published_at"] for r in items if r["published_at"]]
            last_cnt = sum(1 for d in dates if d[:7] == last_month)
            if last_cnt < args.min_last_month:
                continue
            prev_avg = np.mean([sum(1 for d in dates if d[:7] == pm) for pm in two_prev])
            growth = last_cnt / max(prev_avg, 1e-9)
            young = sum(1 for d in dates if d >= recent90) / max(len(dates), 1)
            nov_vals = [r["novelty"] for r in items if r["novelty"] is not None]
            mean_nov = float(np.mean(nov_vals)) if nov_vals else 0.0
            if mean_nov < nov_p50 * args.novelty_floor:
                continue  # эхо перепечаток

            sig_type = None
            if young >= args.young_share and growth >= args.growth_young:
                sig_type = "young"
            elif growth >= args.growth_surge and last_cnt >= args.min_last_month + 3 \
                    and len(items) >= 30:
                sig_type = "surge"
            if not sig_type:
                continue

            # термины и примеры — только по свежему окну: 19-летний бэкфилл
            # иначе загрязняет заголовок алерта лексикой архивной эпохи (mdvsa-2010)
            fresh = [r for r in items if (r["published_at"] or "") >= recent90] or items
            words = defaultdict(int)
            for r in fresh:
                for w in re.findall(r"[a-zA-Z][a-zA-Z0-9_\-]{2,}", (r["title"] or "").lower()):
                    if w not in stop:
                        words[w] += 1
            top_terms = ", ".join(w for w, _ in sorted(words.items(), key=lambda x: -x[1])[:6])
            sample_titles = [r["title"] for r in sorted(
                fresh, key=lambda r: r["published_at"] or "")[-3:]]
            cand = {
                "cluster": c, "size": len(items), "last_cnt": last_cnt,
                "prev_avg": float(prev_avg), "growth": float(growth), "young": float(young),
                "mean_nov": mean_nov, "terms": top_terms, "sample": sample_titles,
                "sig_type": sig_type,
            }
            if lex_stats is not None:  # ветка --lex-boost: z lex-velocity в meta
                ls = lex_stats.get(c) or {}
                cand["lex_z"] = ls.get("z")
                cand["lex_rate1"] = ls.get("rate1")   # fresh/док в W1
                cand["lex_base"] = ls.get("B")        # собственный базовый приток
                cand["lex_K1"] = ls.get("K1")
                cand["lex_n1"] = ls.get("n1")
                cand["lex_p"] = ls.get("p")           # пуассоновский хвост (малые счёты)
                fr = ls.get("fresh") or {}
                cand["lex_terms"] = sorted(fr, key=lambda w: -fr[w])[:8]
            candidates.append(cand)

        candidates.sort(key=lambda x: -x["growth"])
        print(f"Кластеров: {len(by_cluster)}, кандидатов в emerging: {len(candidates)} "
              f"(граф {run_id})")

        for cand in candidates:
            ids = [r["id"] for r in by_cluster[cand["cluster"]]]
            kev_cves, epss_cves = _corroboration(conn, ids)
            cand["kev_cves"] = sorted(kev_cves)[:10]
            cand["epss_hits"] = len(epss_cves)
            cand["kev_hits"] = len(kev_cves)

        existing = {
            r["subject"] for r in conn.execute(
                "SELECT DISTINCT subject FROM alerts WHERE source_type = 'text' "
                "AND created_at >= datetime('now', '-14 days')")}
        # идентичность кластера хранится и в meta алертов (переживает смену слага)
        for r in conn.execute(
                "SELECT meta FROM alerts WHERE source_type = 'text' "
                "AND created_at >= datetime('now', '-14 days')"):
            try:
                existing.add(f"gc:c{json.loads(r['meta'])['cluster']}")
            except Exception:
                pass
        # цепочка lineage последних полных прогонов: кластеры перенумеровываются
        # при пересборке графа — предки тоже считаются «тем же» алертом
        lin_maps = []
        for lr in conn.execute(
                "SELECT params FROM graph_runs "
                "WHERE json_extract(params, '$.period') IS NULL "
                "ORDER BY built_at DESC LIMIT 4"):
            try:
                lin_maps.append(json.loads(lr["params"]).get("lineage") or {})
            except Exception:
                pass

        def identities(cluster: int):
            ids = {f"gc:c{cluster}"}
            for _ in range(3):
                prev = set()
                for s in ids:
                    m = re.fullmatch(r"gc:c(\d+)", s)
                    if m:
                        for lm in lin_maps:
                            if m.group(1) in lm:
                                prev.add(f"gc:c{lm[m.group(1)]['from']}")
                if prev <= ids:
                    break
                ids |= prev
            return ids
        new_alerts = 0
        for cand in candidates:
            # стабильный subject по id кластера; термины только для человека
            subject = f"gc:c{cand['cluster']}"
            sev = "warn" if cand["sig_type"] == "young" else "info"
            if cand.get("kev_hits"):
                sev = {"info": "warn", "warn": "high"}.get(sev, "high")
            lex_mark = (" [LEX]" if args.lex_boost
                        and cand.get("lex_z") is not None
                        and cand["lex_z"] >= LEX_Z_LEVEL else "")
            title = (f"[{cand['sig_type']}]{lex_mark}"
                     f"{' [+KEV]' if cand.get('kev_hits') else ''} "
                     f"Формирующаяся тема: {cand['terms']}")
            body = (
                f"Кластер c{cand['cluster']} ({cand['size']} items), сигнал "
                f"{cand['sig_type']}: {cand['last_cnt']} items за {last_month} против "
                f"~{cand['prev_avg']:.1f}/мес за предыдущие 3 месяца (x{cand['growth']:.1f}); "
                f"{cand['young']:.0%} items моложе 90 дней; средняя новизна "
                f"{cand['mean_nov']:.3f} (p50 корпуса {nov_p50:.3f}).\n"
                f"Подтверждение (fusion): CVE в KEV — {cand.get('kev_hits', 0)}"
                + (f" ({', '.join(cand['kev_cves'][:5])})" if cand.get("kev_cves") else "")
                + f"; CVE с EPSS>=0.5 — {cand.get('epss_hits', 0)}.\n"
                f"Свежие items:\n" + "\n".join(f"  - {t[:100]}" for t in cand["sample"])
            )
            print(f"\n  [{cand['sig_type']}:x{cand['growth']:.1f}] {title} ({cand['size']} items)")
            if identities(cand["cluster"]) & existing:
                print("    (алерт за 14 дней уже есть, пропускаю)")
                continue
            conn.execute(
                "INSERT INTO alerts (created_at, source_type, subject, severity, title, body, "
                "status, meta) VALUES (?, 'text', ?, ?, ?, ?, 'new', ?)",
                (utcnow(), subject, sev, title, body,
                 json.dumps(cand, ensure_ascii=False)),
            )
            new_alerts += 1
            # kill-chain стадия 1 (PREDICTED): предиктивная метка -> усиленное
            # наблюдение. CVE кластера получают записи жизненного цикла; тема
            # без CVE — ключом topic:<id> (место с неявной дверью).
            try:
                from zophiel import lifecycle as _lc

                _lc.ensure_tables(conn)
                _lc.upsert(conn, "topic:" + str(cand["cluster"]), stage=1,
                           product=cand["terms"][:100],
                           detail="предиктивная метка %s x%.1f" %
                                  (cand["sig_type"], cand["growth"]))
                for iid in ids:
                    ecve = conn.execute(
                        "SELECT cve FROM enrichment WHERE item_id = ? AND cve != ''",
                        (iid,)).fetchone()
                    if ecve:
                        _lc.upsert(conn, ecve["cve"], stage=1,
                                   product=cand["terms"][:100],
                                   detail="из предиктивной темы: " + cand["terms"][:60])
            except Exception as _e:
                print("    (lifecycle stage-1: %s)" % _e)
        conn.commit()
        print(f"\nНовых алертов: {new_alerts}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
