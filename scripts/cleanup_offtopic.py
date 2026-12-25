#!/usr/bin/env python3
"""Пометка вне-тематических HN items как off_topic (passed_prefilter=0).

Причина: Algolia search тянет нерелевантные stories (prefix/typo matching), а HN —
tier-1 источник, проходящий префильтр без проверки словарём. Шум семантически «новее»
security-корпуса и всплывает в топ новизны, съедая LLM-бюджет (этап 3).

Пометка, не удаление: данные остаются для аудита, но покидают корпус новизны/графа
(load_corpus и load_matrix фильтруют passed_prefilter=1).
"""

import argparse
import re

from common import ROOT  # noqa: F401

from zophiel.db import connect

# умеренно широкий словарь security-тем; слово-границы, регистронезависимо
VOCAB = re.compile(
    r"\b(secur\w*|vulnerab\w*|exploit\w*|cve-\d|malware|botnet|ransom\w*|backdoor|breach\w*|"
    r"0day|zero.?day|\whack\w*|hacked|hacker|phish\w*|rootkit|worm|iot|firmware|password|"
    r"credential\w*|openssl|trojan|ddos|spyware|keylog\w*|leak\w*|cyber\w*|pentest\w*|"
    r"malicious|escalat\w*|injection|xss|csrf|shellcode|obfusc\w*|cve|RCE|APT|CVE|"
    r"data breach|privacy|surveillan\w*|tor exit node|defcon|blackhat|reverse engineer\w*|"
    r"decrypt\w*|encrypt\w*|sha-?\d+|md5|ssl|tls|firewall|sandbox|exploitdb|metasploit|"
    r"proof of concept|poc)\b",
    re.I,
)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default="hacker-news")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    conn = connect()
    try:
        src = conn.execute("SELECT id FROM sources WHERE name = ?", (args.source,)).fetchone()
        if not src:
            print("источник не найден")
            return 1
        rows = conn.execute(
            "SELECT id, title, body FROM items WHERE first_source_id = ? AND is_duplicate = 0 "
            "AND passed_prefilter = 1",
            (src["id"],),
        ).fetchall()
        off = [r["id"] for r in rows if not VOCAB.search((r["title"] or "") + " " + (r["body"] or ""))]
        print(f"{args.source}: {len(rows)} канонических, вне словаря: {len(off)} "
              f"({len(off) / max(len(rows), 1):.0%})")
        if args.dry_run:
            for r in rows[:0]:
                pass
            sample = conn.execute(
                f"SELECT title FROM items WHERE id IN ({','.join(map(str, off[:8]))})"
            ).fetchall()
            for s in sample:
                print(f"  пример: {(s['title'] or '')[:80]}")
            return 0
        if off:
            conn.executemany(
                "UPDATE items SET passed_prefilter = 0, prefilter_reason = 'off_topic:hn_vocab' "
                "WHERE id = ?",
                [(i,) for i in off],
            )
            conn.commit()
            print(f"помечено off_topic: {len(off)}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
