#!/usr/bin/env python3
"""Шум-рейт и корроборация алертов (план: «сколько было пустого шума»).

Каждый алерт получает вердикт:
  CORROBORATED — событие подтвердилось независимым источником:
    * hot_incident / known_pattern — триггером сам KEV/EPSS/ThreatFox (внешняя
      телеметрия = ground truth по построению);
    * text (кластерный young/surge) — ЛИБО волна продолжилась: >=5 новых items
      в кластере за +7д после алерта, ЛИБО KEV-эхо: CVE из items кластера
      вошёл в KEV в течение +14д.
  NOISE — ни волны, ни эха (кластер выдохся в момент алерта).

Шум-рейт = NOISE / (всего текстовых алертов). n сейчас мал (десятки) —
метрика наберёт силу через месяц накопления; прогон добавлен в maintain.

  python scripts/alert_quality.py [--write docs/alert_quality.md]
"""

import argparse
import json

from common import ROOT  # noqa: F401


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", help="путь md-отчёта")
    args = ap.parse_args()

    import sqlite3
    from datetime import datetime, timedelta

    from zophiel import config

    conn = sqlite3.connect(config.db_path())
    conn.row_factory = sqlite3.Row

    latest = conn.execute(
        "SELECT run_id FROM graph_runs WHERE json_extract(params,'$.period') IS NULL "
        "ORDER BY built_at DESC LIMIT 1").fetchone()["run_id"]

    lines = ["# Качество алертов: корроборация и шум-рейт", "",
             "CORROBORATED = подтверждено независимо (KEV/EPSS-триггер, продолжение "
             "волны >=5 items/+7д, или KEV-эхо +14д). NOISE = ничего из этого.", ""]
    verdicts = []
    for a in conn.execute(
            "SELECT id, created_at, source_type, subject, title, meta FROM alerts "
            "ORDER BY id"):
        created = a["created_at"]
        d = datetime.strptime(created[:19], "%Y-%m-%dT%H:%M:%S")
        plus7 = (d + timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%S")
        plus14 = (d + timedelta(days=14)).strftime("%Y-%m-%d")

        if a["source_type"] in ("hot_incident", "known_pattern"):
            v, why = "CORROBORATED", "триггер — внешняя телеметрия (KEV/EPSS/TF)"
        else:
            m = json.loads(a["meta"] or "{}")
            cid = m.get("cluster")
            v, why = "NOISE", "нет ни волны, ни эха"
            age = datetime.utcnow() - d
            if age < timedelta(days=7):
                v, why = "PENDING", f"окно +7д ещё не прошло ({age.days}д)"
            if cid is not None:
                grew = conn.execute(
                    """SELECT COUNT(*) n FROM graph_clusters gc
                       JOIN items i ON i.id=gc.item_id
                       WHERE gc.run_id=? AND gc.cluster=?
                         AND i.published_at > ? AND i.published_at <= ?""",
                    (latest, cid, created, plus7)).fetchone()["n"]
                if grew >= 5:
                    v, why = "CORROBORATED", f"волна продолжилась: +{grew} items/+7д"
                else:
                    kev_echo = conn.execute(
                        """SELECT COUNT(*) n FROM cve_facts f
                           WHERE f.kev_date IS NOT NULL AND f.kev_date > ?
                             AND f.cve IN (SELECT cve FROM enrichment e
                                           JOIN graph_clusters gc ON gc.item_id=e.item_id
                                           WHERE gc.run_id=? AND gc.cluster=?)""",
                        (created[:10], latest, cid)).fetchone()["n"]
                    if kev_echo:
                        v, why = "CORROBORATED", f"KEV-эхо: {kev_echo} CVE из кластера вошли в KEV"
                    else:
                        # tier-1 эхо: за +14д в кластер пришли items из tier-1 источников
                        t1 = conn.execute(
                            """SELECT COUNT(*) n, GROUP_CONCAT(DISTINCT s.name) srcs
                               FROM graph_clusters gc
                               JOIN items i ON i.id=gc.item_id
                               JOIN sources s ON s.id=i.first_source_id
                               WHERE gc.run_id=? AND gc.cluster=? AND s.tier=1
                                 AND i.published_at > ? AND i.published_at <= ?""",
                            (latest, cid, created,
                             plus14)).fetchone()
                        if t1["n"] >= 3:
                            v, why = "CORROBORATED", (
                                f"tier-1 эхо: +{t1['n']} items ({(t1['srcs'] or '')[:40]})")
        verdicts.append((a["id"], created, a["source_type"], v, why,
                         a["title"][:60]))

    text = [x for x in verdicts if x[2] == "text"]
    mature = [x for x in text if x[3] != "PENDING"]
    noise = [x for x in text if x[3] == "NOISE"]
    corr = [x for x in verdicts if x[3] == "CORROBORATED"]
    pending = [x for x in text if x[3] == "PENDING"]

    hdr = f"{'id':>3} {'дата':<17}{'тип':<14}{'вердикт':<13}почему"
    lines += ["```", hdr]
    for vid, cr, st, v, why, title in verdicts:
        lines.append(f"{vid:>3} {cr[:16]:<17}{st:<14}{v:<13}{why}")
        print(f"{vid:>3} {cr[:16]} {st:<14} {v:<13} {why} | {title}")
    lines.append("```")

    rate = len(noise) / len(mature) if mature else None
    summary = [
        "",
        f"- Всего алертов: {len(verdicts)}; подтверждено: {len(corr)} "
        f"({len(corr)/max(len(verdicts),1):.0%}).",
        f"- Текстовых (могут шуметь): {len(text)}, из них ждут окна +7д (PENDING): "
        f"{len(pending)}.",
        f"- **Шум-рейт ветки A: "
        + (f"{len(noise)}/{len(mature)} = {rate:.0%}**" if mature
           else "n/a — ни один текстовый алерт ещё не состарился на 7 дней**"),
        "",
        "### Как читать",
        "- hot/known_pattern corroborated «по построению» — их триггер и есть внешний "
        "ground truth (CISA/EPSS/ThreatFox); это не самовыполнимый прогноз, а факт "
        "эксплуатации.",
        "- Шум-рейт ветки A считается только по text-алертам (young/surge кластеров) — "
        "это единственный класс, где система рискует крикнуть «волк».",
        f"- n = {len(text)} — статистика вразумительна от ~50 алертов; "
        "пересчитывается каждое обслуживание (maintain).",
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
