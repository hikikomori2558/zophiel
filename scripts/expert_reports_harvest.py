#!/usr/bin/env python3
"""Скачивание и разметка экспертных отчётов для модели 1.

Источники: PortSwigger Research, Project Zero, DFIR Report, Talos, Unit42, watchTrowr.
Каждый отчёт → download → extract text → classify by taxonomy → save to labeled corpus.
"""
import json
import os
import re
import time
from pathlib import Path

import feedparser
import httpx

UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}
OUT_DIR = Path("~/analitics/zophiel/data/ml/expert_reports")
OUT_DIR.mkdir(parents=True, exist_ok=True)

SOURCES = [
    ("portswigger", "https://portswigger.net/research/rss", "parsing_differential"),
    ("project-zero", "https://googleprojectzero.blogspot.com/feeds/posts/default", "technical_boundary"),
    ("dfir-report", "https://thedfirreport.com/feed/", "infrastructure"),
    ("talos", "https://blog.talosintelligence.com/rss/", "infrastructure"),
    ("unit42", "https://unit42.paloaltonetworks.com/feed/", "infrastructure"),
    ("watchtowr", "https://watchtowr.com/feed/", "technical_boundary"),
    ("trailofbits", "https://blog.trailofbits.com/feed/", "protocol_confusion"),
    ("securelist", "https://securelist.com/feed/", "infrastructure"),
    ("welivesecurity", "https://www.welivesecurity.com/feed/", "infrastructure"),
    ("zdi", "https://www.zerodayinitiative.com/rss/", "technical_boundary"),
    ("specterops", "https://posts.specterops.io/feed", "identity_auth"),
    ("sentinelone", "https://www.sentinelone.com/labs/feed/", "infrastructure"),
    ("krebs", "https://krebsonsecurity.com/feed/", "infrastructure"),
    ("schneier", "https://www.schneier.com/feed/atom/", "trust_boundary"),
    ("simonwillison", "https://simonwillison.net/atom/everything/", "ai_agent_trust"),
]

# Классификация по ключевым словам в тексте
KEYWORDS = {
    "parsing_differential": [
        r"deseriali[sz]ation", r"prototype pollution", r"request smuggling",
        r"xss", r"cross-site scripting", r"sql injection", r"command injection",
        r"code injection", r"template injection", r"format string",
        r"parser differential", r"cache poisoning", r"http request",
    ],
    "protocol_confusion": [
        r"protocol downgrade", r"cross-protocol", r"tls.*vulnerability",
        r"ssrf", r"dns rebinding", r"quic", r"http/2", r"http/3",
        r"renegotiation", r"alpaca", r"websocket hijack",
    ],
    "identity_auth": [
        r"oauth", r"saml", r"jwt", r"mfa.*bypass", r"session hijack",
        r"password.*leak", r"credential.*stuffing", r"identity provider",
        r"active directory", r"kerberos", r"ntlm", r"pass-the-hash",
    ],
    "hardware_firmware": [
        r"buffer overflow", r"heap overflow", r"use.after.free",
        r"integer overflow", r"race condition", r"memory corruption",
        r"firmware", r"bootloader", r"bios", r"iot.*vulnerability",
    ],
    "supply_chain": [
        r"supply.chain", r"dependency confusion", r"typosquatting",
        r"malicious.*package", r"npm.*backdoor", r"pypi.*malicious",
        r"build pipeline", r"ci/cd",
    ],
    "trust_boundary": [
        r"privilege escalation", r"access control", r"authorization bypass",
        r"information disclosure", r"data leak", r"idor",
        r"path traversal", r"directory traversal", r"open redirect",
    ],
    "ai_agent_trust": [
        r"prompt injection", r"llm.*security", r"ai.*agent.*attack",
        r"jailbreak", r"model.*poisoning", r"agentic.*risk",
    ],
}


def classify_text(text):
    """Классифицирует текст по ключевым словам."""
    text_lower = text.lower()
    scores = {}
    for cls, patterns in KEYWORDS.items():
        score = sum(1 for p in patterns if re.search(p, text_lower))
        if score > 0:
            scores[cls] = score
    if not scores:
        return None, 0
    best = max(scores, key=scores.get)
    return best, scores[best]


def fetch_full_article(client, url):
    """Скачивает полный текст статьи."""
    try:
        r = client.get(url, timeout=15, follow_redirects=True)
        if r.status_code != 200:
            return ""
        # Простая очистка HTML
        text = re.sub(r'<script[^>]*>.*?</script>', '', r.text, flags=re.DOTALL)
        text = re.sub(r'<style[^>]*>.*?</style>', '', r.text, flags=re.DOTALL)
        text = re.sub(r'<[^>]+>', ' ', text)
        text = re.sub(r'\s+', ' ', text).strip()
        return text[:5000]
    except Exception:
        return ""


def main():
    client = httpx.Client(headers=UA, timeout=20, follow_redirects=True)
    total_downloaded = 0
    total_labeled = 0
    output_file = OUT_DIR / "expert_labeled.jsonl"

    with open(output_file, "a") as out:
        for source_name, feed_url, default_class in SOURCES:
            print(f"\n=== {source_name} ===", flush=True)
            try:
                resp = client.get(feed_url)
                feed = feedparser.parse(resp.content)
                entries = feed.entries[:30]  # до 30 постов с каждого
            except Exception as e:
                print(f"  err: {type(e).__name__}", flush=True)
                continue

            for entry in entries:
                title = (entry.get("title") or "").strip()[:200]
                link = entry.get("link") or ""
                published = entry.get("published") or entry.get("updated") or ""
                summary = (entry.get("summary") or entry.get("description") or "")[:3000]

                if not title or not link:
                    continue

                # Скачиваем полный текст
                full_text = fetch_full_article(client, link)
                body = full_text if len(full_text) > len(summary) else summary

                # Классифицируем
                keyword_class, kw_score = classify_text(title + " " + body)

                # Если ключевые слова не дали результата — используем default
                final_class = keyword_class or default_class

                record = {
                    "source": source_name,
                    "title": title,
                    "url": link,
                    "published": published,
                    "text": body[:3000],
                    "collapsed_class": final_class,
                    "keyword_class": keyword_class,
                    "keyword_score": kw_score,
                    "default_class": default_class,
                }
                out.write(json.dumps(record, ensure_ascii=False) + "\n")
                total_downloaded += 1
                if keyword_class:
                    total_labeled += 1

                if total_downloaded % 10 == 0:
                    print(f"  {total_downloaded} скачано, {total_labeled} размечено", flush=True)

    print(f"\n{'='*60}")
    print(f"ИТОГО: {total_downloaded} отчётов скачано, {total_labeled} размечено ключевыми словами")
    print(f"Файл: {output_file}")

    # Статистика по классам
    from collections import Counter
    classes = Counter()
    for line in open(output_file):
        d = json.loads(line)
        classes[d["collapsed_class"]] += 1
    print("\n=== РАСПРЕДЕЛЕНИЕ ===")
    for cls, n in classes.most_common():
        print(f"  {cls:<25} {n}")


if __name__ == "__main__":
    main()
