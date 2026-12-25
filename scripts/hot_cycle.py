#!/usr/bin/env python3
"""Горячий контур Zophiel (60с): быстрые фиды -> CVE-экстракция -> жизненный
цикл (kill-chain) -> мгновенные уведомления о переходах.

Стадии детектируются из источника элемента:
  advisory/kev-подобные фиды          -> стадия 2 (DISCLOSED) + defender aware
  exploitdb/git-msf/nuclei (код)      -> стадия 3 (POC_DEV)
  poc-in-github / weapon-маркеры      -> стадия 4 (PUBLIC)
  KEV-новый / ThreatFox IOC / EPSS+0.2 -> стадия 5 (EXPLOITED)
Защитники: advisory с patch/fixed/upgrade -> patched; вендорский блог -> aware.

Переходи доставляются: hot_feed.jsonl (append), notify.deliver (TG-готово),
мгновенный scp на vsp inbox (hot/).
"""
import json
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, "/opt/zophiel")
sys.path.insert(0, "/opt/zophiel/scripts")

import httpx

from zophiel import config
from zophiel.collector.net import build_client
from zophiel import lifecycle
from zophiel import notify
from fast_watch import extract_cves

LOOP_SEC = 60
DATA = Path("/opt/zophiel/data")

# быстрые фиды: (имя, url, стадия, defender_hint)
FAST_FEEDS = [
    ("forum-exploitdb", "https://www.exploit-db.com/rss.xml", 3, "unknown"),
    ("git-msf", "https://github.com/rapid7/metasploit-framework/commits/master.atom", 3, "unknown"),
    ("nuclei-templates-feed", "https://github.com/projectdiscovery/nuclei-templates/commits/main.atom", 3, "unknown"),
    ("poc-in-github-feed", "https://poc-in-github.hub.repo.feed.atom", 4, "unknown"),
    ("git-nuclei-commits", "https://github.com/projectdiscovery/nuclei-templates/commits/main.atom", 3, "unknown"),
]

ADVISORY_FEEDS = [
    ("cisa-advisories-mirror", "https://news.google.com/rss/search?q=site:cisa.gov+advisory&hl=en-US&gl=US&ceid=US:en", 2, "aware"),
    ("unit42-blog", "https://unit42.paloaltonetworks.com/feed/", 2, "aware"),
    ("checkpoint-research", "https://research.checkpoint.com/feed/", 2, "aware"),
    ("watchtowr", "https://watchtowr.com/feed/", 2, "aware"),
]

PATCH_WORDS = ("patch", "fixed", "upgrade", "update available", "release fix", "устран")
KEV_URL = "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"


def extract_cves_fallback(text):
    import re
    return re.findall(r"CVE-\d{4}-\d{4,7}", (text or "").upper())


def fetch_feeds(client):
    """Возвращает [(feed, item, stage, defender_hint)]."""
    out = []
    for name, url, stage, dhint in FAST_FEEDS + ADVISORY_FEEDS:
        try:
            r = client.get(url, timeout=12)
            d = feedparser.parse(r.content)
            for e in d.entries[:25]:
                out.append((name, e, stage, dhint))
        except Exception as e:
            print("feed err", name, type(e).__name__)
    return out


def kev_new_cves(conn, known):
    out = []
    try:
        r = client.get(KEV_URL, timeout=20)
        j = r.json()
        for v in j.get("vulnerabilities", []):
            cve = v.get("cveID")
            if cve and cve not in known:
                out.append((cve, v.get("dateAdded", ""), v.get("vendorProject", "") + " " + v.get("product", "")))
    except Exception as e:
        print("kev err", type(e).__name__)
    return out


def deliver_transition(cve, stage_num, stage_name, detail, product):
    """Мгновенная доставка перехода: hot_feed + notify (TG-готово) + vsp."""
    msg = {
        "ts": lifecycle.utcnow(), "cve": cve,
        "stage": stage_num, "stage_name": stage_name,
        "product": (product or "")[:120], "detail": detail[:300],
    }
    hot = DATA / "hot_feed.jsonl"
    with open(hot, "a") as f:
        f.write(json.dumps(msg, ensure_ascii=False) + "\n")
    titles = {
        1: "ВЕРОЯТНОСТЬ", 2: "ОБНАРУЖЕНО", 3: "РАЗРАБОТКА КОДА",
        4: "ПУБЛИЧНО", 5: "АКТИВНАЯ ЭКСПЛУАТАЦИЯ",
    }
    body = ("Стадия %d/5 [%s]\n%s\n%s" %
            (stage_num, titles.get(stage_num, stage_name), detail[:250],
             "Наблюдение усилено, ресурсы обновляются каждые 60с."
             if stage_num == 1 else ""))
    try:
        notify.deliver(body, "[Zophiel L%d] %s: %s" % (stage_num, titles.get(stage_num, ""), cve))
    except Exception as e:
        print("notify err", type(e).__name__)
    return msg


def main():
    conn = sqlite3.connect("/opt/zophiel/data/zophiel.db", timeout=60)
    conn.row_factory = sqlite3.Row
    lifecycle.ensure_tables(conn)
    global client
    with build_client(config.settings()) as client:
        print("hot-cycle стартовал, интервал", LOOP_SEC, "с")
        known_kev = {r[0] for r in conn.execute("SELECT cve FROM cve_facts WHERE kev_date IS NOT NULL")}
        cycle_n = 0
        while True:
            t0 = time.time()
            transitions_all = []
            # 1) быстрые фиды
            for name, e, stage, dhint in fetch_feeds(client):
                title = (e.get("title") or "")
                body = (e.get("summary") or e.get("description") or "")
                cves = extract_cves_fallback(title + " " + body)
                text_low = (title + " " + body).lower()
                patched = any(w in text_low for w in PATCH_WORDS)
                for cve in set(cves):
                    product = title[:100]
                    dfn = "patched" if (dhint == "aware" and patched) else (dhint if dhint != "unknown" else None)
                    tr = lifecycle.upsert(conn, cve, stage=stage, product=product,
                                          defender=dfn,
                                          detail=name + ": " + title[:150])
                    if tr:
                        new_stage = max([int(k.split("->")[-1]) for k in tr
                                         if k.startswith("stage")] or [stage])
                        msg = deliver_transition(cve, new_stage,
                                                 lifecycle.STAGES.get(new_stage, ""),
                                                 ", ".join(tr.keys()) + " | " + name + ": " + title[:120],
                                                 product)
                        transitions_all.append(msg)
            # 2) KEV-дельта -> стадия 5
            for cve, date_added, vendor in kev_new_cves(conn, known_kev):
                known_kev.add(cve)
                conn.execute("INSERT INTO cve_facts (cve, kev_date, kev_desc, updated_at) VALUES (?, ?, ?, ?) ON CONFLICT(cve) DO UPDATE SET kev_date = excluded.kev_date", (cve, date_added, vendor, lifecycle.utcnow()))
                tr = lifecycle.upsert(conn, cve, stage=5, product=vendor, detail="CISA KEV " + str(date_added))
                for k, v in tr.items():
                    transitions_all.append(deliver_transition(cve, 5, "EXPLOITED", "CISA KEV: " + vendor, vendor))
            # 3) widespread-эвристика + сверка телеметрии каждые 10 циклов
            cycle_n = (cycle_n + 1) % 10
            if cycle_n == 0:
                for cve in lifecycle.mark_widespread_if_old(conn):
                    transitions_all.append(deliver_transition(
                        cve, 0, "WIDESPREAD", "защитники: патч широко распространён", ""))
                for (cve,) in conn.execute(
                        "SELECT cve FROM cve_facts WHERE kev_date IS NOT NULL").fetchall():
                    if conn.execute("SELECT 1 FROM vuln_lifecycle WHERE cve = ? AND stage >= 5",
                                    (cve,)).fetchone():
                        continue
                    tr = lifecycle.upsert(conn, cve, stage=5, detail="reconcile: KEV")
                    for k in tr:
                        transitions_all.append(deliver_transition(
                            cve, 5, "EXPLOITED", "reconcile: " + k, ""))
            if transitions_all:
                print(lifecycle.utcnow(), "переходов:", len(transitions_all))
                # мгновенная копия на vsp
                try:
                    import subprocess
                    subprocess.run(["bash", "/opt/zophiel/scripts/hot_push_vsp.sh"],
                                   capture_output=True, timeout=30)
                except Exception:
                    pass
            time.sleep(max(5, LOOP_SEC - (time.time() - t0)))


if __name__ == "__main__":
    main()
