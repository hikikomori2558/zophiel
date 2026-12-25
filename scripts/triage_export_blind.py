#!/usr/bin/env python3
"""Экспорт слепых пакетов для ИИ-слоя (claude -p на сервере)."""
import json
import sys
from pathlib import Path

D = Path("/opt/zophiel/data/llm_triage")
pp = D / "pending.jsonl"
if not pp.exists():
    print("NO_PENDING")
    sys.exit(0)
pkts = [json.loads(l) for l in pp.read_text().splitlines() if l.strip()]
if not pkts:
    print("NO_PENDING")
    sys.exit(0)
parts = []
for p in pkts:
    txts = "\n---\n".join(t[:600] for t in p["texts"][:5])
    parts.append("### ПАКЕТ " + str(p["alert_id"]) + "\n" + txts)
head = (
    "Ты — слепой эксперт-триажер security-исследований. Ниже пакеты публикаций, "
    "каждый — подборка свежих текстов по одной теме из системы мониторинга. Для "
    "каждого пакета реши: описывает ли он НОВУЮ для индустрии идею/технику/класс "
    "угрозы, вокруг которой формируется новое направление (1), или это рутина — "
    "advisory, релизы, туториалы, перепечатки известного (0).\n\n"
    "Правила: суди ТОЛЬКО по текстам. Не используй инструменты, не читай файлы, не "
    "ищи внешний контекст — слепой протокол. Ответ — СТРОГО JSONL, по строке на "
    "пакет: {'alert_id': N, 'is_novel_idea': 0 или 1, 'confidence': 0.0-1.0, "
    "'one_line_reason': '...'} и больше ничего.\n\n")
out = D / "blind_prompt.txt"
out.write_text(head + "\n\n".join(parts), encoding="utf-8")
print("READY: " + str(len(pkts)) + " пакетов -> " + str(out))
