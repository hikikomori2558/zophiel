#!/usr/bin/env python3
"""Telegram-бот Zophiel: AI через claude-code (GLM Coding Plan) + data-driven fallback.

Команды:
  /status — штатность всех подсистем
  /report — сводка по ML моделям и этапам
  /alerts — последние алерты
  /detail <CVE> — полная информация по CVE
  /watch <тема> / /unwatch <тема> / /watchlist — наблюдение
  /hot — топ горячих CVE (EPSS + kill-chain)
  /search <текст> — поиск по корпусу
  Произвольный текст → AI (GLM) + поиск по корпусу как fallback
"""
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.parse

# Секреты + proxy env для claude subprocess
for line in open("/opt/zophiel/.secrets/zophiel.env"):
    if "=" in line and not line.startswith("#"):
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())

TOKEN = os.environ.get("ZOPHIEL_TG_TOKEN", "")
CHAT_ID = os.environ.get("ZOPHIEL_TG_CHAT_ID", "")
PROXY = os.environ.get("ZOPHIEL_TG_PROXY", "")
OWNER_ID = int(CHAT_ID) if CHAT_ID else 0
DB = "/opt/zophiel/data/zophiel.db"
for line in open("/opt/zophiel/.secrets/zophiel.env"):
    if "=" in line and not line.startswith("#"):
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())

TOKEN = os.environ.get("ZOPHIEL_TG_TOKEN", "")
CHAT_ID = os.environ.get("ZOPHIEL_TG_CHAT_ID", "")
PROXY = os.environ.get("ZOPHIEL_TG_PROXY", "")
OWNER_ID = int(CHAT_ID) if CHAT_ID else 0
DB = "/opt/zophiel/data/zophiel.db"

import httpx

TG_HEADERS = {}
TG_PROXY = PROXY if PROXY else None


def tg_api(method, params=None):
    url = f"https://api.telegram.org/bot{TOKEN}/{method}"
    if params:
        url += "?" + "&".join(f"{k}={v}" for k, v in params.items())
    proxies = {"all://": PROXY} if PROXY else None
    r = httpx.get(url, timeout=30, proxy=proxies)
    return r.json()


def send_message(chat, text, reply_to=None):
    for i in range(0, len(text), 4000):
        chunk = text[i:i+4000]
        params = {"chat_id": chat, "text": chunk, "parse_mode": "HTML"}
        if reply_to:
            params["reply_to_message_id"] = reply_to
        try:
            httpx.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage",
                       json=params, timeout=30,
                       proxy={"all://": PROXY} if PROXY else None)
        except Exception as e:
            print(f"send err: {e}")


# === Data queries ===

def q_status():
    conn = sqlite3.connect(DB, timeout=30)
    lines = ["<b>📊 ZOPHIEL STATUS</b>\n"]
    # services
    services = subprocess.run(
        ["systemctl", "is-active", "zophiel-webui", "zophiel-hotcycle", "zophiel-fastwatch"],
        capture_output=True, text=True).stdout.split()
    for n, s in zip(["webui", "hot_cycle", "fast_watch"], services):
        lines.append(f"  {'✅' if s == 'active' else '❌'} {n}: {s}")
    # data
    items = conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
    alerts = conn.execute("SELECT COUNT(*) FROM alerts WHERE status='new'").fetchone()[0]
    kev = conn.execute("SELECT COUNT(*) FROM cve_facts WHERE kev_date IS NOT NULL").fetchone()[0]
    srcs = conn.execute("SELECT COUNT(*) FROM sources WHERE enabled=1 AND last_status NOT LIKE 'error%'").fetchone()[0]
    srcs_total = conn.execute("SELECT COUNT(*) FROM sources WHERE enabled=1").fetchone()[0]
    lines.append(f"\n📊 Items: {items} | Alerts: {alerts}")
    lines.append(f"KEV: {kev} | Sources: {srcs}/{srcs_total} OK")
    # issues
    fails = conn.execute(
        "SELECT stage, COUNT(*) n FROM run_metrics WHERE started_at > datetime('now','-4 hours') AND errors > 0 GROUP BY stage"
    ).fetchall()
    if fails:
        lines.append(f"\n⚠️ Issues (4h):")
        for f in fails:
            lines.append(f"  {f[0]}: {f[1]} errors")
    else:
        lines.append(f"\n✅ No issues in last 4h")
    conn.close()
    return "\n".join(lines)


def q_report():
    conn = sqlite3.connect(DB, timeout=30)
    lines = ["<b>🤖 ML МОДЕЛИ</b>\n"]
    # sweep
    try:
        sweep = open("/opt/zophiel/data/ml_sweep_results.json").read()
        results = json.loads(sweep)
        lines.append("<b>Peak sweep результаты:</b>")
        for r in sorted(results, key=lambda x: x["params"]):
            lines.append(f"  {r['params']}p → F1={r['macro_f1']}")
    except:
        lines.append("  Sweep: результаты в data/ml_sweep_results.json")
    lines.append(f"\n<b>Модель 1</b>: MLP v3 F1=0.8764 ✅ (в проде)")
    lines.append(f"<b>Модель 2</b>: EPSS→KEV AUC=0.9573 ✅ (в проде)")
    lines.append(f"<b>Модель 3</b>: Fusion — ждёт 48ч прод-данных")
    conn.close()
    return "\n".join(lines)


def q_alerts():
    conn = sqlite3.connect(DB, timeout=30)
    conn.row_factory = sqlite3.Row
    lines = ["<b>🚨 ПОСЛЕДНИЕ АЛЕРТЫ</b>\n"]
    for r in conn.execute(
            "SELECT id, created_at, source_type, severity, title FROM alerts "
            "WHERE status='new' ORDER BY id DESC LIMIT 15"):
        sev = {"high": "🔴", "warn": "🟡", "info": "🔵", "critical": "🔥"}.get(r["severity"], "⚪")
        lines.append(f"  {sev} #{r['id']} [{r['source_type']}] {r['title'][:70]}")
    if not lines[1:]:
        lines.append("  Нет новых алертов")
    conn.close()
    return "\n".join(lines)


def q_detail(cve_id):
    conn = sqlite3.connect(DB, timeout=30)
    conn.row_factory = sqlite3.Row
    lines = [f"<b>🔍 {cve_id}</b>\n"]
    r = conn.execute("SELECT * FROM cve_facts WHERE cve=?", (cve_id,)).fetchone()
    if r:
        lines.append(f"EPSS: {r['epss']}")
        lines.append(f"EPSS delta: {r['epss_delta']}")
        lines.append(f"KEV: {'YES' if r['kev_date'] else 'NO'}" + (f" ({r['kev_date']})" if r["kev_date"] else ""))
        if r["kev_desc"]:
            lines.append(f"KEV: {r['kev_desc'][:80]}")
        lines.append(f"ThreatFox: {'YES' if r['threatfox'] else 'NO'}")
    r = conn.execute("SELECT * FROM vuln_lifecycle WHERE cve=?", (cve_id,)).fetchone()
    if r:
        stages = {1: "PREDICTED", 2: "DISCLOSED", 3: "POC_DEV", 4: "PUBLIC", 5: "EXPLOITED"}
        lines.append(f"\nLifecycle: {stages.get(r['stage'], r['stage'])}")
        lines.append(f"Defenders: {r['defender_state']}")
        lines.append(f"Product: {r['product'][:60]}")
    events = conn.execute(
        "SELECT ts, kind, value, detail FROM lifecycle_events WHERE cve=? "
        "ORDER BY id DESC LIMIT 8", (cve_id,)).fetchall()
    if events:
        lines.append(f"\n<b>События</b>")
        for e in events:
            lines.append(f"  {e['ts'][5:16]} {e['kind']}={e['value']} | {e['detail'][:50]}")
    items = conn.execute("""
        SELECT i.title, i.mlp_class FROM items i
        JOIN enrichment e ON e.item_id=i.id WHERE e.cve=?
        AND i.is_duplicate=0 LIMIT 5""", (cve_id,)).fetchall()
    if items:
        lines.append(f"\n<b>Связанные items ({len(items)})</b>")
        for it in items:
            lines.append(f"  [{it['mlp_class'] or '—'}] {it['title'][:60]}")
    conn.close()
    return "\n".join(lines)


def q_hot():
    conn = sqlite3.connect(DB, timeout=30)
    conn.row_factory = sqlite3.Row
    lines = ["<b>🔥 ГОРЯЧИЕ CVE (EPSS + kill-chain)</b>\n"]
    for r in conn.execute("""
        SELECT cve, epss, kev_date, epss_delta FROM cve_facts
        WHERE epss >= 0.5 AND epss IS NOT NULL
        ORDER BY epss DESC LIMIT 15"""):
        kev = "🔴 KEV" if r["kev_date"] else "🟡"
        lines.append(f"  {kev} {r['cve']} EPSS={r['epss']:.3f}")
    conn.close()
    return "\n".join(lines)


def q_search(query):
    conn = sqlite3.connect(DB, timeout=30)
    conn.row_factory = sqlite3.Row
    words = query.split()[:3]
    conditions = " AND ".join(
        f"(title LIKE '%{w}%' OR body LIKE '%{w}%')" for w in words
        if len(w) > 2)
    if not conditions:
        return "Слишком короткий запрос"
    rows = conn.execute(
        f"SELECT id, title, mlp_class FROM items "
        f"WHERE is_duplicate=0 AND ({conditions}) "
        f"ORDER BY id DESC LIMIT 10").fetchall()
    if not rows:
        return f"Ничего не найдено по «{query}»"
    lines = [f"<b>🔍 Поиск: {query}</b>\n"]
    for r in rows:
        cls = r["mlp_class"] or "—"
        lines.append(f"  [{cls[:12]}] {r['title'][:70]}")
    conn.close()
    return "\n".join(lines)


# === Watchlist ===
WATCHLIST = "/opt/zophiel/data/watchlist.json"


def load_watchlist():
    try:
        return json.load(open(WATCHLIST))
    except:
        return {"topics": []}


def ai_query(question):
    """Вопрос к claude-code (GLM Coding Plan) через прокси."""
    context = (
        "Ты — AI-ассистент системы Zophiel (пассивный threat-intel).\n"
        "Отвечай кратко и по делу. Контекст:\n"
        "- Debian server, 12 ядер, 7ГБ RAM\n"
        "- Модели: MLP классификатор (F1=0.8795), EPSS→KEV (AUC=0.9573)\n"
        "- Kill-chain: 5 стадий, 1839 записей\n"
        "- Данные: 223K items, 365K CVE, 1733 KEV\n"
        "- Источники: 55 фидов\n\n"
        f"Вопрос: {question}"
    )

    env = dict(os.environ)
    env["ALL_PROXY"] = "socks5h://127.0.0.1:20170"
    env["CLAUDE_CODE_DISABLE_UNKNOWN_MODEL_WINDOW_ENFORCEMENT"] = "1"

    try:
        r = subprocess.run(
            ["claude", "-p", "--max-turns", "2", context],
            capture_output=True, text=True, timeout=300,
            cwd="/tmp", env=env)
        return r.stdout[:4000] if r.stdout else None
    except subprocess.TimeoutExpired:
        return None
    except Exception as e:
        return None


def save_watchlist(wl):
    json.dump(wl, open(WATCHLIST, "w"), indent=1)


# === Main loop ===

def main():
    print("TG Bot запущен (data-driven, без AI)", flush=True)
    offset = 0
    while True:
        try:
            proxy = {"all://": PROXY} if PROXY else None
            r = httpx.get(
                f"https://api.telegram.org/bot{TOKEN}/getUpdates",
                params={"offset": offset, "limit": 10, "timeout": 30},
                timeout=40, proxy=proxy)
            updates = r.json()
            if not updates.get("ok"):
                time.sleep(5)
                continue

            for u in updates.get("result", []):
                offset = max(offset, u["update_id"] + 1)
                msg = u.get("message") or u.get("edited_message")
                if not msg:
                    continue
                chat_id = msg["chat"]["id"]
                text = (msg.get("text") or "").strip()
                user_id = msg.get("from", {}).get("id", 0)

                if user_id != OWNER_ID:
                    send_message(chat_id, "⛔ Доступ только владельцу")
                    continue
                if not text:
                    continue

                print(f"[TG] {text[:60]}", flush=True)

                if text == "/start":
                    send_message(chat_id,
                        "🤖 <b>Zophiel Data Bot</b>\n\n"
                        "/status — штатность\n"
                        "/report — ML модели\n"
                        "/alerts — алерты\n"
                        "/detail CVE-XXXX — инфо по CVE\n"
                        "/hot — горячие CVE\n"
                        "/search текст — поиск\n"
                        "/watch тема — наблюдение\n"
                        "/watchlist — список\n\n"
                        "Или текст — найду в корпусе")
                elif text == "/status":
                    send_message(chat_id, q_status())
                elif text == "/report":
                    send_message(chat_id, q_report())
                elif text == "/alerts":
                    send_message(chat_id, q_alerts())
                elif text == "/hot":
                    send_message(chat_id, q_hot())
                elif text.startswith("/detail "):
                    send_message(chat_id, q_detail(text.split()[1].upper()))
                elif text.startswith("/search "):
                    send_message(chat_id, q_search(text[8:]))
                elif text.startswith("/watch "):
                    topic = text[7:].strip()
                    wl = load_watchlist()
                    if topic not in wl["topics"]:
                        wl["topics"].append(topic)
                        save_watchlist(wl)
                    send_message(chat_id, f"👁 Наблюдение за «{topic}» включено")
                elif text.startswith("/unwatch "):
                    topic = text[9:].strip()
                    wl = load_watchlist()
                    if topic in wl["topics"]:
                        wl["topics"].remove(topic)
                        save_watchlist(wl)
                    send_message(chat_id, f"👁 «{topic}» снято с наблюдения")
                elif text == "/watchlist":
                    wl = load_watchlist()
                    if wl["topics"]:
                        send_message(chat_id, "👁 Watchlist:\n  " + "\n  ".join(wl["topics"]))
                    else:
                        send_message(chat_id, "👁 Watchlist пуст")
                elif text.startswith("/"):
                    send_message(chat_id, f"Неизвестная команда: {text.split()[0]}\nИспользуй /start для списка")
                else:
                    # Текст без / → сначала AI (GLM), fallback — поиск
                    send_message(chat_id, "🤔 Думаю...")
                    ai_response = ai_query(text)
                    if ai_response and "err" not in ai_response.lower()[:10]:
                        send_message(chat_id, ai_response[:4000])
                    else:
                        send_message(chat_id, q_search(text))

        except KeyboardInterrupt:
            break
        except Exception as e:
            print(f"err: {e}", flush=True)
            time.sleep(5)


if __name__ == "__main__":
    main()
