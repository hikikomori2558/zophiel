"""RSS/Atom-адаптер с условными запросами ETag/Last-Modified (ТЗ 3.1.2).

Фолбэк: если основной URL закрыт бот-стеной (403), а в meta.mirror задан
публичный агрегатор (напр. Google News RSS site:-запрос) — берём элементы оттуда.
"""

from __future__ import annotations

import json
from typing import Dict, List, Tuple

import feedparser

from ..textutil import normalize_url, sha256_hex, strip_html
from .base import FetchedItem, struct_to_iso
from .net import FetchError, fetch_url


def fetch_items(row, client, cfg: dict) -> Tuple[List[FetchedItem], Dict[str, str]]:
    meta = json.loads(row["meta"] or "{}")
    headers = {}
    if row["etag"]:
        headers["If-None-Match"] = row["etag"]
    if row["last_modified"]:
        headers["If-Modified-Since"] = row["last_modified"]
    if meta.get("user_agent"):
        headers["User-Agent"] = meta["user_agent"]

    c = cfg["collector"]
    try:
        resp = fetch_url(
            client,
            row["url"],
            headers=headers or None,
            accept=(200, 304),
            retries=int(c.get("retries", 5)),
            backoff_base=float(c.get("backoff_base_s", 2.0)),
        )
        mirror_used = False
    except FetchError:
        mirror_url = meta.get("mirror")
        if not mirror_url:
            raise
        # бот-стена на основном фиде: публичное зеркало без условных заголовков
        resp = fetch_url(client, mirror_url, accept=(200, 304), retries=1)
        mirror_used = True
    if resp.status_code == 304:
        return [], {}

    feed = feedparser.parse(resp.content)
    items: List[FetchedItem] = []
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
        items.append(
            FetchedItem(
                guid=guid,
                url_norm=url_norm,
                title=title,
                body=body,
                published_at=published,
                raw_extra={"feed_title": feed.feed.get("title", "")},
            )
        )

    new_state: Dict[str, str] = {}
    if not mirror_used:
        if resp.headers.get("etag"):
            new_state["etag"] = resp.headers["etag"]
        if resp.headers.get("last-modified"):
            new_state["last_modified"] = resp.headers["last-modified"]
    return items, new_state
