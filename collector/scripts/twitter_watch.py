#!/usr/bin/env python3
"""twitter_watch: слежение за исследователями в X/Twitter.

X закрыл бесплатные пути (API v2 free мёртв, embed-timeline JS-пуст, публичные
RSSHub отдали 503). Рабочие стратегии, по приоритету:

  1. Nitter-инстансы с живого списка status.d420.de (rss:true) + резервный
     хардкод; пути /@h/rss и /h/rss; прямo и через SOCKS-прокси (xray) —
     часть инстансов банит датацентровые IP.
  2. Пул camoufox на nitter-страницах (SPA-рендер) — если CAMOUFOX_POOL_URLS.

Хендлы: config/twitter_watch.json (["hasherezade", ...]). Tweets -> items
Zophiel через родной дедуп (guid = url твита). Идемпотентен; крон каждые 2ч.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import feedparser  # noqa: E402

WATCH_CFG = ROOT / "config/twitter_watch.json"
STATUS_API = "https://status.d420.de/api/v1/instances"
FALLBACK_INSTANCES = [
    "https://nitter.kareem.one",
    "https://nitter.poast.org",
    "https://lightbrd.com",
    "https://nitter.privacyredirect.com",
]
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def http_get(url: str, *, socks: str | None = None, timeout: float = 15) -> tuple:
    """(status, bytes) через urllib; socks — curl --socks5-hostname фолбэк."""
    if socks:
        # urllib не умеет socks: curl как транспорт (он же проходит TLS-стены)
        import subprocess

        r = subprocess.run(
            ["curl", "-s", "--max-time", str(int(timeout)),
             "--socks5-hostname", socks.split("//")[-1], "-A", UA,
             "-w", "\\n%{http_code}", url],
            capture_output=True, timeout=timeout + 5)
        out = (r.stdout or b"").rsplit(b"\\n", 1)
        code = int(out[1].strip() or 0) if len(out) == 2 else 0
        return code, out[0]
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, b""
    except Exception:
        return 0, b""


def nitter_instances() -> list:
    code, body = http_get(STATUS_API, timeout=12)
    out = []
    if code == 200:
        try:
            hosts = json.loads(body).get("hosts", [])
            out = [h["url"].rstrip("/") for h in hosts
                   if h.get("rss") and h.get("points", 0) > 20]
        except Exception:
            pass
    return (out + FALLBACK_INSTANCES)[:8]


def feed_items_from_rss(xml: bytes, handle: str):
    feed = feedparser.parse(xml)
    if feed.bozo and not feed.entries:
        return None
    from zophiel.collector.base import FetchedItem
    from zophiel.textutil import sha256_hex, strip_html

    items = []
    for e in feed.entries:
        link = e.get("link") or ""
        title = strip_html(e.get("title") or "")[:280]
        body = strip_html(e.get("description") or e.get("summary") or "")[:4000]
        if not title and not body:
            continue
        guid = link if link.startswith("http") else \
            f"tw:{handle}:{sha256_hex(title + body[:200])}"
        items.append(FetchedItem(
            guid=guid, url_norm=link, title=title or body[:80], body=body,
            published_at=None,
            raw_extra={"twitter_handle": handle, "via": "nitter"}))
    return items


async def run(args) -> int:
    zophiel_root = Path(args.zophiel_root)
    if zophiel_root.exists():
        sys.path.insert(0, str(zophiel_root))
    import zophiel.collector.base  # разорвать цикл импортов
    from zophiel.pipeline.dedup import upsert_item
    from zophiel.pipeline.prefilter import Prefilter

    handles = json.loads(WATCH_CFG.read_text()).get("handles", [])
    socks = os.environ.get("ZC_SOCKS_PROXY", "socks5://127.0.0.1:20170")
    instances = nitter_instances()
    print(f"хендлов: {len(handles)} | nitter-инстансов: {len(instances)}", flush=True)

    conn = sqlite3.connect(args.zophiel_db)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    import yaml

    kw_path = zophiel_root / "config/keywords.yaml"
    cfg = yaml.safe_load(kw_path.read_text()) or {} if kw_path.exists() else {}
    pf = Prefilter(cfg.get("prefilter") or cfg or {})

    total_new = total_dup = 0
    for h in handles:
        got = None
        for inst in instances:
            for path in (f"/{h}/rss", f"/@{h}/rss"):
                for use_socks in (False, True):
                    url = inst + path
                    code, body = http_get(url, socks=socks if use_socks else None)
                    if code == 200 and body[:200].lstrip().startswith(b"<"):
                        got = feed_items_from_rss(body, h)
                        if got:
                            break
                if got:
                    break
            if got:
                break
            await asyncio.sleep(1.5)
        if not got:
            print(f"  @{h:<20} PARKED (все инстансы отказали)")
            continue

        now = time.strftime("%Y-%m-%dT%H:%M:%SZ")
        row = conn.execute(
            "SELECT * FROM sources WHERE name = ?", (f"twitter@{h}",)).fetchone()
        if not row:
            conn.execute(
                """INSERT INTO sources (name, type, url, tier, poll_interval_minutes, enabled, meta)
                   VALUES (?, 'rss', ?, 2, 120, 1, ?)""",
                (f"twitter@{h}", f"https://x.com/{h}",
                 json.dumps({"via": "nitter-rotation"})))
            conn.commit()
            row = conn.execute(
                "SELECT * FROM sources WHERE name = ?", (f"twitter@{h}",)).fetchone()
        new = dup = 0
        for it in got:
            v = upsert_item(conn, it, row, pf)
            if v == "new":
                new += 1
            else:
                dup += 1
        conn.execute(
            "UPDATE sources SET last_fetch_at=?, last_success_at=?, last_status='ok' WHERE id=?",
            (now, now, row["id"]))
        conn.commit()
        total_new += new
        total_dup += dup
        print(f"  @{h:<20} items={len(got)} new={new} dup={dup}")

    print(f"\\nИтого twitter: new={total_new} dup={total_dup}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--zophiel-root", default=str(Path.home() /
                                                "Downloads/analitics/zophiel"))
    ap.add_argument("--zophiel-db", required=True)
    return asyncio.run(run(*[ap.parse_args()]))


if __name__ == "__main__":
    raise SystemExit(main())
