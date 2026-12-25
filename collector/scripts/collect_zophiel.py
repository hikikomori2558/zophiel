#!/usr/bin/env python3
"""Раннер zophiel-collector: пассивный сбор по профилям -> items Zophiel.

Поток: профиль каталога (config/zophiel_feeds) -> RegionalSourceWorker.scrape
(conditional GET, детекция челленджей, прокси-политика) -> feedparser ->
FetchedItem -> zophiel.pipeline.dedup.upsert_item (родной дедуп Zophiel).

Без Redis: воркер вызывается напрямую, output_queue — no-op.
Пример:
  python scripts/collect_zophiel.py --zophiel-root ~/analitics/zophiel \
      --zophiel-db ~/analitics/zophiel/data/zophiel.db --source-id us_unit42_blog
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import feedparser  # noqa: E402
import urllib.request  # noqa: E402


class NoopQueue:
    """Минимальный интерфейс output_queue для прямого вызова scrape()."""

    async def publish(self, _record) -> None:  # pragma: no cover
        return None


def make_task(target_url: str, source_id: str):
    from scraper_orchestration.core.contracts import ScrapeTask

    return ScrapeTask(
        target_url=target_url,
        parser_type="regional_source",
        payload={"source_id": source_id, "query": {}},
    )


def record_to_items(record, source_id: str, artifact_root: Path):
    """RegionalSourceRecord -> список FetchedItem (zophiel).

    Не-JSON транспорты платформа хранит как артефакты (document.artifact_only);
    тело читаем из artifact store.
    """
    from zophiel.collector.base import FetchedItem
    from zophiel.collector.rss import struct_to_iso
    from zophiel.textutil import normalize_url, sha256_hex, strip_html

    document = record.data.get("document")
    if isinstance(document, dict) and document.get("artifact_only"):
        ref = next(iter(record.artifacts), None)
        if ref is None:
            raise ValueError("artifact_only документ без артефакта")
        uri = ref.uri.removeprefix("file://")
        path = Path(uri)
        if not path.is_absolute():
            path = artifact_root / uri
        raw = path.read_bytes()
    elif isinstance(document, (bytes, str)):
        raw = document
    else:
        raw = json.dumps(document, ensure_ascii=False)

    items, _ = _parse_feed_bytes(
        raw.encode("utf-8", "replace") if isinstance(raw, str) else raw,
        source_id)
    headers = dict(record.data.get("response", {}).get("headers", {}))
    return items, headers


def _parse_feed_bytes(raw: bytes, sid: str) -> tuple:
    """Байты RSS/Atom -> ([FetchedItem], headers-словарь может быть пустым)."""
    from zophiel.collector.base import FetchedItem
    from zophiel.collector.rss import struct_to_iso
    from zophiel.textutil import normalize_url, sha256_hex, strip_html

    feed = feedparser.parse(raw)
    if feed.bozo and not feed.entries:
        raise ValueError(f"feed не разобран: {getattr(feed, 'bozo_exception', '?')}")

    items = []
    for e in feed.entries:
        link = e.get("link") or e.get("id") or ""
        url_norm = normalize_url(link) if link.startswith("http") else link.strip()
        title = strip_html(e.get("title") or "").strip()
        content = ""
        if e.get("content"):
            content = e["content"][0].get("value", "")
        if not content:
            content = e.get("summary") or e.get("description") or ""
        body = strip_html(content)
        published = struct_to_iso(e.get("published_parsed") or e.get("updated_parsed"))
        guid = url_norm if url_norm.startswith("http") else "rss:" + sha256_hex(title + body[:200])
        if not title:
            if not body:
                continue
            title = body[:80]
        items.append(FetchedItem(
            guid=guid, url_norm=url_norm, title=title, body=body,
            published_at=published,
            raw_extra={"collector_source_id": sid,
                       "feed_title": feed.feed.get("title", "")},
        ))
    return items, {}


def camoufox_fetch(url: str, wait_s: float = 8.0) -> dict:
    """Fetch через пул camoufox-контейнеров (CAMOUFOX_POOL_URLS)."""
    pool = [u.strip().rstrip("/") for u in
            os.environ.get("CAMOUFOX_POOL_URLS", "").split(",") if u.strip()]
    if not pool:
        raise RuntimeError("пул camoufox не настроен")
    import random as _r

    target = _r.choice(pool)
    body = json.dumps({"url": url, "wait_s": wait_s}).encode()
    req = urllib.request.Request(target + "/fetch", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=70) as r:
        return json.loads(r.read().decode())


FEED_LINK_RE = None  # compiled lazily


def feed_url_from_html(html: str, page_url: str):
    """RSS/Atom-ссылка из HTML-страницы (блоги часто отдают HTML на /feed)."""
    import re
    from urllib.parse import urljoin

    global FEED_LINK_RE
    if FEED_LINK_RE is None:
        FEED_LINK_RE = re.compile(
            '<link[^>]+type=["\'](?:application/(?:rss|atom)\\+xml)["\'][^>]*>',
            re.I)
    for tag in FEED_LINK_RE.findall(html[:50_000]):
        m = re.search(r'href=["\']([^"\']+)["\']', tag, re.I)
        if m:
            return urljoin(page_url, m.group(1))
    return None


def find_source_row(conn, url: str, name_hint: str):
    """Существующий источник Zophiel по URL; иначе создаём collector/*."""
    row = conn.execute("SELECT * FROM sources WHERE url = ?", (url,)).fetchone()
    if row:
        return row, False
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ")
    cur = conn.execute(
        """INSERT INTO sources (name, type, url, tier, poll_interval_minutes, enabled, meta)
           VALUES (?, 'rss', ?, 2, 60, 1, ?)""",
        (name_hint, url, json.dumps({"collector": "zophiel-collector"})),
    )
    conn.commit()
    return conn.execute("SELECT * FROM sources WHERE id = ?", (cur.lastrowid,)).fetchone(), True


async def run(args) -> int:
    from scraper_orchestration.parsers.regional_source import (
        RegionalSourceWorker,
        RegionalSourceRecord,
    )
    from scraper_orchestration.regional.catalog import RegionalSourceCatalog

    zophiel_root = Path(args.zophiel_root).resolve()
    if zophiel_root.exists():
        sys.path.insert(0, str(zophiel_root))

    catalog = RegionalSourceCatalog.from_directory(args.catalog)
    profiles = list(catalog.profiles())
    if args.source_id:
        profiles = [p for p in profiles if p.source_id == args.source_id]
    if not profiles:
        print("Профили не найдены", file=sys.stderr)
        return 2

    from scraper_orchestration.storage.artifacts import LocalArtifactStore

    artifact_store = LocalArtifactStore(
        root_path=str(Path(args.zophiel_db).parent / "collector_artifacts"))

    worker = RegionalSourceWorker(
        "regional_source", NoopQueue(), result_model=RegionalSourceRecord,
        catalog=catalog, artifact_store=artifact_store,
    )

    conn = sqlite3.connect(args.zophiel_db)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")

    from scraper_orchestration.mutation import MutationManager

    # state живёт ВНЕ каталога профилей: from_directory грузит все *.json
    mgr = MutationManager(
        Path(args.catalog).parent.parent / "config/parsing_state.json",
        proxy_url=os.environ.get("ZC_SOCKS_PROXY", "socks5://127.0.0.1:20170"),
        pool_urls=[u.strip() for u in
                   os.environ.get("CAMOUFOX_POOL_URLS", "").split(",") if u.strip()])

    # ключевые слова префильтра — из конфига Zophiel
    import zophiel.collector.base  # разрывает цикл импортов пакета
    from zophiel.pipeline.prefilter import Prefilter
    from zophiel.pipeline.dedup import upsert_item

    cfg_path = zophiel_root / "config.yaml"
    keywords = {}
    if cfg_path.exists():
        import yaml

        cfg = yaml.safe_load(cfg_path.read_text()) or {}
        keywords = cfg.get("prefilter") or cfg.get("keywords") or {}
    pf = Prefilter(keywords)

    total_new = total_dup = 0
    for profile in profiles:
        sid = profile.source_id
        task = make_task(str(profile.endpoint_url), sid)
        st = mgr.state(sid)
        if st.level >= 1 and os.environ.get("TOOL_SOCKS_PROXY_URL"):
            task.payload["proxy_url"] = os.environ["TOOL_SOCKS_PROXY_URL"]
        record = None
        try:
            record = await worker.scrape(task)
            mgr.report_success(sid)
        except Exception as exc:
            new_level = mgr.escalate(sid, type(exc).__name__)
            print(f"  {sid:<44} challenge({type(exc).__name__}) -> "
                  f"уровень {new_level} ({mgr.level_name(sid)})")
            if new_level >= 2:
                import time as _t

                feed_url = None
                res = {}
                for _att in range(3):  # рейт-лимит: пауза + другой контейнер
                    try:
                        res = camoufox_fetch(str(profile.endpoint_url))
                    except Exception as _e:
                        res = {"html": "", "meta": {"error": str(_e)[:80]}}
                    _head = res.get("html", "")[:500].lstrip().lower()
                    if (_head.startswith("<?xml") or _head.startswith("<rss")
                            or _head.startswith("<feed")):
                        feed_url = str(profile.endpoint_url)
                        break
                    _fu = feed_url_from_html(res.get("html", ""),
                                             str(profile.endpoint_url))
                    if _fu:
                        feed_url = _fu
                        break
                    await asyncio.sleep(4.0 + 2.0 * _att)
                html0 = res.get("html", "")[:500].lstrip().lower()
                is_feed = feed_url == str(profile.endpoint_url)
                if feed_url:
                    try:
                        if not is_feed:
                            res = camoufox_fetch(str(feed_url))
                        items2, _h2 = _parse_feed_bytes(
                            res.get("html", "").encode("utf-8", "replace"), sid)
                        src_row2, _c2 = find_source_row(conn, str(feed_url), sid)
                        new2 = dup2 = 0
                        for it in items2:
                            v = upsert_item(conn, it, src_row2, pf)
                            if v == "new":
                                new2 += 1
                            else:
                                dup2 += 1
                        conn.commit()
                        total_new += new2
                        total_dup += dup2
                        mgr.report_success(sid)
                        print(f"  {sid:<44} CAMOUFOX OK items={len(items2)} "
                              f"new={new2} dup={dup2}")
                        continue
                    except Exception as exc2:
                        print(f"  {sid:<44} camoufox-фолбэк FAIL: {exc2}")
            continue

        try:
            items, headers = record_to_items(record, sid, artifact_store.root_path)
        except ValueError as exc:
            print(f"  {sid:<44} PARSE-FAIL: {exc}")
            continue

        src_row, created = find_source_row(conn, str(profile.endpoint_url), sid)
        new = dup = 0
        for it in items:
            verdict = upsert_item(conn, it, src_row, pf)
            if verdict == "new":
                new += 1
            else:
                dup += 1
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ")
        conn.execute(
            """UPDATE sources SET last_fetch_at=?, last_success_at=?, last_status='ok',
                 error_count=0,
                 etag=COALESCE(?, etag), last_modified=COALESCE(?, last_modified)
               WHERE id=?""",
            (now, now, headers.get("etag"), headers.get("last-modified"), src_row["id"]),
        )
        conn.commit()
        total_new += new
        total_dup += dup
        status = record.data["response"]["status"]
        print(f"  {sid:<44} HTTP {status} items={len(items)} new={new} dup={dup}"
              f"{' (src создан)' if created else ''}")

    print(f"\nИтого: new={total_new} dup={total_dup} по {len(profiles)} профилям")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--zophiel-root", default=str(Path.home() /
                                                "Downloads/analitics/zophiel"))
    ap.add_argument("--zophiel-db", required=True)
    ap.add_argument("--catalog", default=str(ROOT / "config/zophiel_feeds"))
    ap.add_argument("--source-id", default=None)
    args = ap.parse_args()
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
