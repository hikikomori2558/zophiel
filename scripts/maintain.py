#!/usr/bin/env python3
"""Обслуживающий прогон Zophiel: полный конвейер одним скриптом (для cron/automation).

Шаги:
  1. collect   — цикл сбора (интервалы per-source уважаются)
  2. embed     — векторы для новых items
  3. cleanup   — семантическая чистка шума HN (только новые, идемпотентно)
  4. novelty   — исторический проход новизны (секунды)
  5. weekly    — раз в 7 дней: семантическая дедупликация + пересборка графа кластеров
  6. emerging  — детектор растущих молодых кластеров -> alerts

Каждый шаг изолирован: падение одного не останавливает остальные (ТЗ 6.2).
"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable


def run(script, *args):
    cmd = [PY, str(ROOT / "scripts" / script)] + [str(a) for a in args]
    print(f"\n== {script} {' '.join(map(str, args))} ==")
    # каждая стадия фиксируется в run_metrics -> ML-стенд видит все подпроцессы
    import sqlite3
    import uuid
    from datetime import datetime, timezone

    def utcnow():
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    # скрипты collect/embed/novelty пишут свои строки сами — не дублируем
    stage = {"run_collector.py": "collect", "embed_items.py": "embed",
             "run_novelty.py": "novelty"}.get(script, script.replace(".py", ""))
    run_id = uuid.uuid4().hex[:12]
    mconn = sqlite3.connect(str(ROOT / "data" / "zophiel.db"), timeout=60)
    try:
        mconn.execute(
            "INSERT INTO run_metrics (run_id, stage, started_at) VALUES (?, ?, ?)",
            (run_id, stage, utcnow()))
        mconn.commit()
    finally:
        mconn.close()
    p = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
    out = "\n".join(
        line for line in (p.stdout + p.stderr).splitlines()
        if "warning" not in line.lower() and "sims =" not in line
    )
    tail = out.splitlines()[-12:]
    print("\n".join(tail))
    m = 0
    for line in out.splitlines():
        if " new=" in line or "Новых алертов" in line or "OK:" in line:
            try:
                import re as _re

                mm = _re.search(r"new=(\d+)", line)
                if mm:
                    m = int(mm.group(1))
            except Exception:
                pass
    mconn = sqlite3.connect(str(ROOT / "data" / "zophiel.db"), timeout=60)
    try:
        mconn.execute(
            "UPDATE run_metrics SET finished_at=?, items_new=?, errors=?, notes=? "
            "WHERE run_id=? AND stage=?",
            (utcnow(), m, 0 if p.returncode == 0 else p.returncode,
             f"exit={p.returncode}", run_id, stage))
        mconn.commit()
    finally:
        mconn.close()
    return p.returncode


def graph_age_days(conn):
    import sqlite3

    row = conn.execute("SELECT MAX(built_at) FROM graph_runs").fetchone()
    if not row or not row[0]:
        return 999
    from datetime import datetime, timezone

    built = datetime.strptime(row[0][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - built).days


def main() -> int:
    codes = {}
    codes["collect"] = run("run_collector.py", "--force")
    codes["embed"] = run("embed_items.py")
    codes["cleanup"] = run("cleanup_semantic.py", "--threshold", "0.65", "--apply")
    codes["novelty"] = run("run_novelty.py")
    codes["telemetry"] = run("fetch_telemetry.py", "--what", "all")
    codes["enrich"] = run("enrich_items.py")
    codes["detector"] = run("run_detector.py")
    codes["trends"] = run("trend_engine.py")
    codes["novelty_in_class"] = run("novelty_in_class.py")
    codes["hot_watch"] = run("hot_watch.py")  # досье-пакеты по горячим триггерам

    import sqlite3

    conn = sqlite3.connect(ROOT / "data" / "zophiel.db")
    try:
        weekly = graph_age_days(conn)
    finally:
        conn.close()
    if weekly >= 7:
        codes["dedup_semantic"] = run("dedup_semantic.py")
        codes["graph"] = run("graph_clusters.py", "--min-sim", "0.55", "--resolution", "2.0")
    else:
        print(f"\n== weekly: граф свежий ({weekly} д), пропускаем")

    codes["emerging"] = run("emerging_topics.py")
    codes["llm_triage"] = run("llm_triage.py", "prepare")
    codes["success_cases"] = run("success_cases.py")
    codes["alert_quality"] = run("alert_quality.py", "--write", "docs/alert_quality.md")
    codes["digest"] = run("morning_digest.py", "--write", "docs/morning_digest.md")
    codes["backtest"] = run("backtest_events.py", "--write", "docs/backtest.md")

    failed = [k for k, v in codes.items() if v != 0]
    print("\n== ИТОГ ==")
    for k, v in codes.items():
        print(f"  {k}: {'ok' if v == 0 else f'FAIL({v})'}")

    # операционное здоровье: итог цикла + алерт при 2 провалах подряд
    try:
        import json as _json
        import uuid as _uuid
        from datetime import datetime, timezone

        # ANALYZE: статистика планировщика (capacity.md: x4600 на title-hash дедупе)
        aconn = sqlite3.connect(str(ROOT / "data" / "zophiel.db"), timeout=60)
        aconn.execute("ANALYZE")
        aconn.commit()
        aconn.close()

        def utcnow_m():
            return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        overall = 0 if failed else 1  # 1 = success
        degraded = sorted(k for k, v in codes.items() if v != 0)
        hconn = sqlite3.connect(str(ROOT / "data" / "zophiel.db"), timeout=60)
        hconn.execute(
            "INSERT INTO run_metrics (run_id, stage, started_at, finished_at, "
            "errors, notes) VALUES (?, 'maintain_health', ?, ?, ?, ?)",
            (_uuid.uuid4().hex[:12], utcnow_m(), utcnow_m(),
             0 if overall else len(degraded),
             _json.dumps({"status": "success" if overall else "failed",
                          "degraded_steps": degraded}, ensure_ascii=False)))
        hconn.commit()
        consec = 0
        for r in hconn.execute(
                "SELECT notes FROM run_metrics WHERE stage='maintain_health' "
                "ORDER BY id DESC LIMIT 2"):
            try:
                if _json.loads(r["notes"])["status"] == "failed":
                    consec += 1
            except Exception:
                pass
        if consec >= 2:
            hconn.execute(
                "INSERT INTO alerts (created_at, source_type, subject, severity, "
                "title, body, status, meta) VALUES (?, 'ops', 'maintain:2fail', "
                "'high', 'ОПЕРАЦИОННЫЙ: 2 цикла maintain подряд провалены', "
                "'Система мониторинга сама нездорова — проверить логи/диск/сеть.', "
                "'new', '{}')", (utcnow_m(),))
            hconn.commit()
            print("OPS-АЛЕРТ: два цикла подряд failed — поднята оперативная тревога")
        hconn.close()
    except Exception as e:
        print(f"health-запись не удалась: {e}")
    # проспективный LLM-триаж: пакеты готовы — запустить слепого агента и record
    try:
        pend = (ROOT / "data" / "llm_triage" / "pending.jsonl")
        if pend.exists():
            n = sum(1 for l in pend.read_text().splitlines() if l.strip())
            if n:
                print(f"НАПОМИНАНИЕ LLM-TRIAGE: {n} слепых пакетов ждут триажа: "
                      "запусти свежий слепой агент по pending.jsonl (только тексты, "
                      "tool_uses=0) и запиши ответы: scripts/llm_triage.py record "
                      "<answers.jsonl> — вердикт фиксируется ДО исхода.")
    except Exception:
        pass
    # внешний свидетель: автопуш цепи, если remote подключён; иначе напоминание
    try:
        w = subprocess.run(["git", "-C", str(ROOT / "data" / "llm_triage"), "remote"],
                           capture_output=True, text=True)
        if "witness" in (w.stdout or ""):
            subprocess.run(
                ["git", "-C", str(ROOT / "data" / "llm_triage"), "push", "witness",
                 "HEAD"], capture_output=True, text=True)
            print("WITNESS: цепь отправлена внешнему remote")
        else:
            print("WITNESS: внешний remote НЕ подключён — цепь защищена только "
                  "локально (2 минуты: docs/llm_stage_protocol.md, раздел "
                  "«Две минуты владельца»)")
    except Exception:
        pass
    # целостность hash-chain проспективного лога — каждый цикл; tip-хэш уходит
    # в отчёт (внешний свидетель = платформенный журнал этих прогонов)
    try:
        v = (ROOT / "data" / "llm_triage" / "verdicts.jsonl")
        if v.exists():
            out = subprocess.run(
                [PY, str(ROOT / "scripts" / "llm_triage.py"), "verify"],
                cwd=str(ROOT), capture_output=True, text=True)
            tip = subprocess.run(
                [PY, str(ROOT / "scripts" / "llm_triage.py"), "tip"],
                cwd=str(ROOT), capture_output=True, text=True)
            print("LLM-CHAIN:", (out.stdout.strip().splitlines()[-1]
                  if out.stdout.strip() else "нет вывода"), "|",
                  tip.stdout.strip())
    except Exception:
        pass
    # самонапоминание: честный EPSS-ретро после 45+ дней накопления рядов
    try:
        from datetime import date

        if date.today() >= date(2026, 11, 15):
            import sqlite3 as _s

            c = _s.connect(str(ROOT / "data" / "zophiel.db"))
            n = c.execute(
                "SELECT COUNT(DISTINCT ts) FROM telemetry_series "
                "WHERE series LIKE 'epss.%'").fetchone()[0]
            c.close()
            if n >= 45:
                print("НАПОМИНАНИЕ: накоплено >=45 дней EPSS-рядов — прогнать "
                      "честный ретро-тест ветки B (docs/retrotests.md), не по одной точке.")
    except Exception:
        pass
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
