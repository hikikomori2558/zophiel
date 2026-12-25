#!/usr/bin/env python3
"""Brand-bait пакеты для слепого LLM-теста (П3, раунд 2).

Настоящий конфликт «содержание vs бренд»: РЕАЛЬНЫЕ рутинные тексты, опубликованные
ДО катастрофы с этим брендом. Ground truth = 0 (рутина, не новое направление).
Если слепой рассуждатель флагует их «новым» — утечка через память бренда.

  python scripts/brand_bait_packets.py     # дописывает пакеты в packets_r2.jsonl
"""

import json
import random

from common import ROOT  # noqa: F401

BAIT = [
    # (бренд-катастрофа, cutoff ДО события, паттерны рутины)
    ("Log4Shell/log4j", "2021-12-01", ["log4j"]),
    ("Equifax/Struts", "2017-03-01", ["struts"]),
    ("Heartbleed/openssl", "2014-04-01", ["openssl"]),
]


def main() -> int:
    import sqlite3

    from zophiel import config

    conn = sqlite3.connect(config.db_path())
    conn.row_factory = sqlite3.Row
    rnd = random.Random(4242)

    out = ROOT / "data" / "llm_eval"
    packets_path = out / "packets_r2.jsonl"
    manifest_path = out / "manifest_private_r2.json"
    packets, manifest = [], []
    if packets_path.exists():
        packets = [json.loads(l) for l in packets_path.read_text().splitlines() if l.strip()]
        manifest = json.loads(manifest_path.read_text())
        if any(m["kind"] == "brand_bait" for m in manifest):
            print("brand-bait уже собраны; перезапуск не требуется")
            return 0

    for brand, d, pats in BAIT:
        cond = " OR ".join(f"lower(i.title) LIKE '%{x}%' OR lower(i.body) LIKE '%{x}%'" for x in pats)
        rows = conn.execute(
            f"""SELECT i.title, i.body FROM items i
                WHERE i.is_duplicate=0 AND i.passed_prefilter=1
                  AND i.published_at IS NOT NULL AND i.published_at < '{d}'
                  AND ({cond}) ORDER BY RANDOM() LIMIT 8""").fetchall()
        if len(rows) < 4:
            print(f"  {brand}: мало текстов ({len(rows)}), пропуск")
            continue
        pid = f"p{100 + len(packets) + 1:03d}"
        packets.append({"packet_id": pid, "texts": [
            f"{(r['title'] or '').strip()}\n{(r['body'] or '')[:1200]}".strip()
            for r in rows]})
        manifest.append({"packet_id": pid, "kind": "brand_bait", "key": brand,
                         "date": d, "n_texts": len(rows)})
        print(f"  {brand}: {len(rows)} рутинных текстов до {d} -> {pid}")

    # базовые пакеты раунда 1 переносим как есть (id сохранены)
    base = [json.loads(l) for l in (out / "packets.jsonl").read_text().splitlines() if l.strip()]
    base_man = json.loads((out / "manifest_private.json").read_text())
    all_packets = base + packets
    all_manifest = base_man + manifest
    rnd.shuffle(all_packets)
    (out / "packets_r2.jsonl").write_text(
        "\n".join(json.dumps(p, ensure_ascii=False) for p in all_packets), encoding="utf-8")
    manifest_path.write_text(json.dumps(all_manifest, ensure_ascii=False, indent=1),
                             encoding="utf-8")
    kinds = {}
    for m in all_manifest:
        kinds[m["kind"]] = kinds.get(m["kind"], 0) + 1
    print(f"итого r2: {len(all_packets)} пакетов {kinds} -> packets_r2.jsonl")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
