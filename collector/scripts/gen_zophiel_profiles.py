#!/usr/bin/env python3
"""Генерация профилей zophiel-collector для больных источников Zophiel.

Читает zophiel.db: включённые rss/atom-источники с ошибками или без items.
Пишет профили каталога (schema платформы) в config/zophiel_feeds/<name>.json.
Идемпотентен: перезаписывает существующие профили.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]

TLD_COUNTRY = {"ru": "RU", "ua": "UA", "kz": "KZ", "by": "BY", "il": "IL",
               "de": "DE", "fr": "FR", "uk": "GB", "jp": "JP", "cn": "CN"}


def country_for(url: str) -> str:
    host = urlsplit(url).netloc.split(":")[0].lower()
    tld = host.rsplit(".", 1)[-1]
    if tld in TLD_COUNTRY:
        return TLD_COUNTRY[tld]
    return "US"


def profile_for(name: str, url: str) -> dict:
    host = urlsplit(url).netloc.split(":")[0]
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:60]
    cc = country_for(url)
    return {
        "schema_version": 1,
        "profile_revision": "v1",
        "source_id": f"{cc.lower()}_{slug}"[:64],
        "country_code": cc,
        "region_codes": [],
        "title": f"Zophiel feed: {name}",
        "owner": host,
        "homepage_url": f"https://{host}",
        "endpoint_url": url,
        "transport": "rss_atom",
        "run_state": "active",
        "access": "public",
        "automated_collection_allowed": True,
        "robots_policy": "explicitly_allowed",
        "allow_redirect_hosts": [host],
        "languages": ["en"],
        "data_classes": ["aggregate"],
        "source_schema": "zophiel.feed/raw",
        "sensitivity": "internal",
        "retention_days": 365,
        "max_response_bytes": 5_000_000,
        "requests_per_minute": 6,
        "verified_at": time.strftime("%Y-%m-%d"),
        "verification_urls": [url],
        "notes": "Сгенерировано gen_zophiel_profiles.py из zophiel.db (больной источник).",
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--zophiel-db", required=True)
    ap.add_argument("--out", default=str(ROOT / "config/zophiel_feeds"))
    ap.add_argument("--zero-items", action="store_true",
                    help="включить источники без единого item")
    ap.add_argument("--all", action="store_true",
                    help="все включённые rss/atom-источники (нагрузочный тест)")
    args = ap.parse_args()

    conn = sqlite3.connect(f"file:{args.zophiel_db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """SELECT s.name, s.url, s.error_count, s.last_status,
                  (SELECT COUNT(*) FROM items i WHERE i.first_source_id = s.id) n
           FROM sources s WHERE s.enabled = 1"""
    ).fetchall()

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    # накопленные redirect-хосты не теряем при регенерации
    prior_redirects: dict[str, list[str]] = {}
    for jf in out_dir.glob("*.json"):
        try:
            old = json.loads(jf.read_text())
            prior_redirects[old["source_id"]] = old.get("allow_redirect_hosts", [])
        except Exception:
            continue
    made = skipped = 0
    for r in rows:
        broken = (r["error_count"] or 0) > 0 or (r["last_status"] or "").startswith("error")
        starving = args.zero_items and r["n"] == 0
        everything = getattr(args, "all", False)
        if not (broken or starving or everything):
            continue
        url = r["url"] or ""
        if not url.startswith("http"):
            continue
        prof = profile_for(r["name"], url)
        extra = prior_redirects.get(prof["source_id"])
        if extra:
            prof["allow_redirect_hosts"] = sorted(
                set(prof["allow_redirect_hosts"]) | set(extra))
        path = out_dir / f"{prof['source_id']}.json"
        path.write_text(json.dumps(prof, ensure_ascii=False, indent=2))
        made += 1
        print(f"  {prof['source_id']:<44} ← {r['name']} (items={r['n']}, err={r['error_count']})")
    print(f"Профилей: {made} → {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
