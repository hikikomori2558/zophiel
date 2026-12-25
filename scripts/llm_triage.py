#!/usr/bin/env python3
"""Проспективный LLM-триаж живых алертов (настоящий assumed_trust-этап).

НЕИЗМЕНЯЕМОСТЬ (суть метода): канонический лог data/llm_triage/verdicts.jsonl —
append-only на уровне кода: единственная операция записи — open(..., "a");
UPDATE/DELETE лога в коде не существует. Каждая запись несёт hash =
sha256(canonical(record без hash)) и prev_hash = hash предыдущей записи; первая
порция (17 вердиктов 2026-10-01) закреплена генезис-якорем с полным sha256 файла
на момент создания. --verify прогоняет цепочку и якорь; любая правка задним
числом ломает цепочку и обнаруживается. Опровержённые предсказания НЕ удаляются —
рядом дописывается запись type=outcome (тоже в цепочке).

--prepare: слепые пакеты из свежих текстов кластеров новых text/hot-алертов.
--record answers.jsonl: вердикты + таймстемп + hash-chain.
--criteria: дописывает ПРЕДРЕГИСТРИРОВАННЫЕ критерии корроборации (до исхода).
--verify: проверка целостности цепочки и якоря.
"""

import argparse
import hashlib
import json
import sys

from common import ROOT  # noqa: F401

TRIAGE_DIR = ROOT / "data" / "llm_triage"
VERDICTS = TRIAGE_DIR / "verdicts.jsonl"


def _canonical(rec: dict) -> str:
    return json.dumps({k: v for k, v in rec.items() if k != "hash"},
                      ensure_ascii=False, sort_keys=True)


def _rec_hash(rec: dict) -> str:
    return hashlib.sha256(_canonical(rec).encode()).hexdigest()


def _last_hash() -> str:
    if not VERDICTS.exists():
        return ""
    last = ""
    for line in VERDICTS.read_text().splitlines():
        if line.strip():
            try:
                last = json.loads(line).get("hash") or ""
            except Exception:
                last = ""
    return last


def _append(rec: dict) -> str:
    rec["prev_hash"] = _last_hash()
    rec["hash"] = _rec_hash(rec)
    with open(VERDICTS, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec["hash"]


def ensure_genesis() -> None:
    """Генезис-якорь: один раз фиксирует sha256 уже существующего содержимого
    (в т.ч. пустого). Цепь без якоря считается неверифицируемой (verify=FAIL)."""
    TRIAGE_DIR.mkdir(parents=True, exist_ok=True)
    if not VERDICTS.exists():
        VERDICTS.write_text("", encoding="utf-8")
    lines = [l for l in VERDICTS.read_text().splitlines() if l.strip()]
    if any('"chain_genesis"' in l for l in lines):
        return
    body = "\n".join(lines) + "\n" if lines else ""
    _append({"type": "chain_genesis",
             "file_sha256": hashlib.sha256(body.encode()).hexdigest(),
             "n_records": len(lines),
             "ts": _now()})
    print(f"chain_genesis: закреплено {len(lines)} записей")


def _now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def verify() -> int:
    lines = [l for l in VERDICTS.read_text().splitlines() if l.strip()]
    prev = ""
    genesis_seen = False
    pre_genesis_body = []
    ok = True
    for line in lines:
        rec = json.loads(line)
        if not genesis_seen and rec.get("type") != "chain_genesis":
            pre_genesis_body.append(line)
            continue
        if rec.get("type") == "chain_genesis":
            body = "\n".join(pre_genesis_body) + "\n" if pre_genesis_body else ""
            if hashlib.sha256(body.encode()).hexdigest() != rec["file_sha256"]:
                print("ЯКОРЬ НЕ СХОДИТСЯ: догенезисная часть изменена")
                ok = False
            genesis_seen = True
            prev = rec["hash"]
            continue
        if rec.get("prev_hash") != prev:
            print(f"ЦЕПЬ НАРУШЕНА на записи ts={rec.get('ts')} alert={rec.get('alert_id')}")
            ok = False
        if _rec_hash(rec) != rec.get("hash"):
            print(f"ХЭШ ЗАПИСИ НЕ СХОДИТСЯ: ts={rec.get('ts')} (отредактирована?)")
            ok = False
        prev = rec.get("hash", "")
    if not genesis_seen:
        print("ЦЕПЬ БЕЗ ГЕНЕЗИС-ЯКОРЯ — неверифицируема")
        ok = False
    print(f"проверено записей: {len(lines)}; цепь "
          f"{'ЦЕЛА' if ok else 'НАРУШЕНА'}")
    return 0 if ok else 1


def prepare() -> int:
    import sqlite3

    from zophiel import config

    TRIAGE_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.db_path(), timeout=60)
    conn.row_factory = sqlite3.Row
    done = set()
    vf = TRIAGE_DIR / "verdicts.jsonl"
    if vf.exists():
        done = {json.loads(l)["alert_id"] for l in vf.read_text().splitlines()
                if l.strip() and '"type"' not in l[:30]}

    latest = conn.execute(
        "SELECT run_id FROM graph_runs WHERE json_extract(params,'$.period') IS NULL "
        "ORDER BY built_at DESC LIMIT 1").fetchone()["run_id"]
    packets = []
    for a in conn.execute(
            """SELECT id, source_type, subject, meta FROM alerts
               WHERE status = 'new' AND source_type IN ('text', 'hot_incident')
               ORDER BY id"""):
        if a["id"] in done:
            continue
        try:
            cid = json.loads(a["meta"] or "{}").get("cluster")
        except Exception:
            cid = None
        texts = []
        if cid is not None:
            texts = [f"{(r['title'] or '').strip()}\n{(r['body'] or '')[:1000]}".strip()
                     for r in conn.execute(
                         f"""SELECT i.title, i.body FROM graph_clusters gc
                             JOIN items i ON i.id = gc.item_id
                             WHERE gc.run_id = ? AND gc.cluster = ?
                               AND i.published_at >= date('now', '-30 day')
                             ORDER BY i.published_at DESC LIMIT 8""", (latest, cid))]
        if not texts:
            continue
        packets.append({"alert_id": a["id"], "texts": texts})
    (TRIAGE_DIR / "pending.jsonl").write_text(
        "\n".join(json.dumps(p, ensure_ascii=False) for p in packets), encoding="utf-8")
    print(f"LLM-TRIAGE: {len(packets)} слепых пакетов готовы (pending.jsonl); "
          f"уже с вердиктами: {len(done)}")
    # ОБЯЗАТЕЛЬНОЕ ОБЪЯВЛЕНИЕ ПРОГОНА В ЦЕПИ ДО запуска агента: неписанные
    # попытки становятся видимыми сиротами (audit). Смешивание/повтор отклонит record.
    ensure_genesis()
    if packets:
        body = "\n".join(json.dumps(p, ensure_ascii=False, sort_keys=True)
                         for p in packets)
        _append({"type": "triage_run", "ts": _now(),
                 "run_id": "run-" + _now().replace(":", "").replace("-", "")[:-1],
                 "alert_ids": sorted(p["alert_id"] for p in packets),
                 "packets_sha256": hashlib.sha256(body.encode()).hexdigest()})
    _git_commit("prepare")
    return 0


def _git_commit(tag: str) -> None:
    """Локальная git-история как второй слой: правка задним числом требует
    переписывания git-истории (заметно в reflog). Внешний пуш — командой
    witness-push, когда появится remote (см. docs/llm_stage_protocol.md)."""
    import subprocess

    d = str(TRIAGE_DIR)
    if not (TRIAGE_DIR / ".git").exists():
        subprocess.run(["git", "init", "-q"], cwd=d, capture_output=True)
    subprocess.run(["git", "add", "-A"], cwd=d, capture_output=True)
    subprocess.run(["git", "commit", "-qm", f"llm_triage {tag} {_now()}"],
                   cwd=d, capture_output=True)


def record(path: str) -> int:
    import sqlite3

    from zophiel import config

    # анти-отбор: record принимает только ПОЛНЫЙ набор под ПОСЛЕДНИЙ объявленный
    # triage_run, однократно; повтор, смешивание попыток и чужие наборы отклоняются
    lines = [json.loads(l) for l in VERDICTS.read_text().splitlines() if l.strip()]
    runs = [r for r in lines if r.get("type") == "triage_run"]
    if not runs:
        print("ОТКАЗ: нет объявленного triage_run — прогон не был предобъявлен в цепи")
        return 1
    run = runs[-1]
    recorded_in_run = {r["alert_id"] for r in lines
                       if r.get("run_id") == run["run_id"] and "alert_id" in r}
    if recorded_in_run:
        print(f"ОТКАЗ: run {run['run_id']} уже записан ({len(recorded_in_run)} вердиктов) "
              "— повторная запись попытки запрещена")
        return 1
    answers = [json.loads(l) for l in open(path, encoding="utf-8") if l.strip()]
    ans_ids = sorted({a["alert_id"] for a in answers})
    if ans_ids != sorted(run["alert_ids"]):
        print(f"ОТКАЗ: набор ответов не совпадает с объявленным прогоном "
              f"(ответы {ans_ids} != run {sorted(run['alert_ids'])}) — "
              "слияние/подмена попыток запрещены")
        return 1
    pending = {p["alert_id"]: p for p in answers}
    now = _now()
    conn = sqlite3.connect(config.db_path(), timeout=60)
    conn.row_factory = sqlite3.Row
    n = 0
    for a in answers:
        aid = a.get("alert_id")
        rec = {"ts": now, "run_id": run["run_id"], "alert_id": aid,
               "is_novel_idea": int(a.get("is_novel_idea", 0)),
               "confidence": float(a.get("confidence", 0)),
               "reason": (a.get("one_line_reason") or "")[:200]}
        _append(rec)
        meta = conn.execute("SELECT meta FROM alerts WHERE id=?", (aid,)).fetchone()
        m = json.loads(meta["meta"] or "{}") if meta else {}
        m["llm_verdict"] = rec
        conn.execute("UPDATE alerts SET meta=? WHERE id=?",
                     (json.dumps(m, ensure_ascii=False), aid))
        n += 1
    conn.commit()
    conn.close()
    _append({"type": "run_result", "ts": _now(), "run_id": run["run_id"],
             "n_verdicts": n, "novel": sum(1 for a in answers if a.get("is_novel_idea"))})
    _git_commit("record")
    print(f"LLM-TRIAGE: записано {n} вердиктов {now} (run {run['run_id']}, "
          "append-only, hash-chain)")
    verify()
    return 0


def audit() -> int:
    """Целостность + сироты: каждый triage_run обязан иметь run_result."""
    ok = verify() == 0
    lines = [json.loads(l) for l in VERDICTS.read_text().splitlines() if l.strip()]
    runs = {r["run_id"]: r for r in lines if r.get("type") == "triage_run"}
    results = {r["run_id"] for r in lines if r.get("type") == "run_result"}
    orphans = [rid for rid in runs if rid not in results]
    if orphans:
        print(f"СИРОТЫ ({len(orphans)}) — прогоны без записанных результатов "
              "(потенциально отброшенные попытки):")
        for rid in orphans:
            print(f"  {rid}: alerts={runs[rid]['alert_ids']}")
    else:
        print("сирот нет: каждый объявленный прогон закрыт результатом")
    return 0 if ok and not orphans else 1


def tip() -> int:
    h = _last_hash()
    print(f"LLM-CHAIN tip={h[:16]} records={sum(1 for l in VERDICTS.read_text().splitlines() if l.strip())}")
    return 0


def witness_push(remote: str) -> int:
    import subprocess

    r = subprocess.run(["git", "-C", str(TRIAGE_DIR), "push", remote, "HEAD"],
                       capture_output=True, text=True)
    print(r.stdout or r.stderr)
    return r.returncode


# ПРЕДРЕГИСТРИРОВАННЫЕ критерии корроборации — зафиксированы ДО исхода
# (2026-10-01T05:5xZ). Изменение задним числом невозможно: запись в цепочке.
CRITERIA = [
    {"key": "ai-malware", "alert_ids": [2],
     "confirmed_if": "до 2026-12-31 >= 2 РАЗНЫХ tier-1 вендоров (Microsoft/Google/"
                     "Talos/Unit42/Mandiant/SentinelLabs/ESET/Proofpoint) публикуют "
                     "существенный анализ ИИ-генерируемой или автономной малвари "
                     "КАК КЛАССА (не единичный кейс); иначе REFUTED",
     "refuted_if": "остались единичные кейсы/маркетинг без вторых независимых "
                   "анализов класса"},
    {"key": "redflick-technique", "alert_ids": [9, 30],
     "confirmed_if": "до 2026-12-31 техника RedFlick упомянута >= 3 независимыми "
                     "источниками ПОСЛЕ 2026-10-01 (детекции/репорты других вендоров "
                     "или охотничьи запросы), т.е. вышла за пределы первооткрывателя; "
                     "иначе REFUTED",
     "refuted_if": "техника осталась одноисточниковой (только Microsoft/его ретрансли)"},
    {"key": "ai-agent-weaponization-k8s", "alert_ids": [15],
     "confirmed_if": "до 2026-12-31 >= 2 независимых от ThreatDown инцидента/публикации "
                     "о захвате opensource ИИ-агент-фреймворков как импланта "
                     "(перезапись персоны/SOUL.md-стиль или эквивалент) от других "
                     "вендоров/исследователей; иначе REFUTED",
     "refuted_if": "единственный кейс Carbonato/Hermes без повторений"},
]


# ПРОТОКОЛЬНЫЕ критерии итога всего эксперимента — предрегистрированы ДО исходов
# (2026-10-01, по требованию владельца). Изменение задним числом невозможно.
PROTOCOL_CRITERIA = {
    "deadline": "2026-12-31",
    "confirm_method": ">=2 из 3 предрегистрированных направлений CONFIRMED по своим "
                      "критериям И проспективная precision (confirmed/(confirmed+"
                      "refuted) по всем зрелым вердиктам) >= 50% при n_flagged >= 10 "
                      "-> метод подтверждён, включать в продакшн как аннотацию "
                      "(через обычные holdout-ворота)",
    "refute_method": "<=1 из 3 CONFIRMED или precision < 50% -> метод не работает, "
                     "направление закрывается; система остаётся curation+confirmation",
    "insufficient_data": "если к 2026-12-31 n_flagged < 10 -> ЕДИНСТВЕННОЕ продление "
                         "до 2027-03-31 с решением по тем же порогам БЕЗ возможности "
                         "дальнейших продлений",
    "false_negative_audit": "в декабре аудируются 20 вердиктов 'рутина' на пропущенные "
                            "новые направления; miss rate > 20% -> полнота метода "
                            "недостаточна (фиксируется отдельно от precision)",
    "interpretation_limits": [
        "рассуждатель той же семьи моделей, что и постановщик (GLM); системное "
        "слепое пятно семьи не детектируется внутренними тестами — результат НЕ "
        "кросс-проверен независимой линейкой моделей",
        "brand-bait 13/13 — один класс приманки (десериализация/инъекция под "
        "брендом), не универсальная устойчивость по таксономии",
        "ретро slow-burn n=2 — потолок глубины корпуса, не свойство метода",
    ],
}


def criteria() -> int:
    ensure_genesis()
    have = {json.loads(l).get("key") for l in VERDICTS.read_text().splitlines()
            if l.strip() and '"criteria"' in l[:40]}
    for c in CRITERIA:
        if c["key"] in have:
            continue
        _append({"type": "criteria", "ts": _now(), **c})
        print(f"критерий зафиксирован: {c['key']}")
    verify()
    return 0


def protocol() -> int:
    ensure_genesis()
    if any('"protocol_criteria"' in l[:60]
           for l in VERDICTS.read_text().splitlines() if l.strip()):
        print("протокольные критерии уже в цепи")
        return 0
    _append({"type": "protocol_criteria", "ts": _now(), **PROTOCOL_CRITERIA})
    print("протокольные критерии итога предрегистрированы в цепи")
    verify()
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("prepare")
    r = sub.add_parser("record")
    r.add_argument("answers")
    sub.add_parser("criteria")
    sub.add_parser("protocol")
    sub.add_parser("verify")
    sub.add_parser("audit")
    sub.add_parser("tip")
    w = sub.add_parser("witness-push")
    w.add_argument("remote")
    args = ap.parse_args()
    if args.cmd == "prepare":
        return prepare()
    if args.cmd == "criteria":
        return criteria()
    if args.cmd == "protocol":
        return protocol()
    if args.cmd == "verify":
        return verify()
    if args.cmd == "audit":
        return audit()
    if args.cmd == "tip":
        return tip()
    if args.cmd == "witness-push":
        return witness_push(args.remote)
    return record(args.answers)


if __name__ == "__main__":
    raise SystemExit(main())
