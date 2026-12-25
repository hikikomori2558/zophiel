"""Дневной токен-бюджет LLM (ТЗ 6.3): трать → проверяй → ОТКЛАДЫВАЙ, не теряй.

Счётчик живёт в data/budget.json (дата + потрачено). spend(n) при исчерпании
возвращает {"allowed": False, "deferred_until": "завтра"} — вызывающий код
ОБЯЗАН оставить задачу в очереди (llm-очередь переиграется на следующий день),
а не отбрасывать. Эмуляция исчерпания для дриллов: seed(date, spent=budget).
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

STATE = Path(__file__).resolve().parents[1] / "data" / "budget.json"


def _load(today: str) -> dict:
    if STATE.exists():
        try:
            s = json.loads(STATE.read_text())
            if s.get("date") == today:
                return s
        except Exception:
            pass
    return {"date": today, "spent": 0}


def spend(n: int, budget: int = 200000, today: str | None = None) -> dict:
    """Потратить n токенов; при нехватке — отказ с датой пересчёта (завтра)."""
    day = today or date.today().isoformat()
    s = _load(day)
    remaining = budget - s["spent"]
    if n > remaining:
        tomorrow = (datetime.strptime(day, "%Y-%m-%d") + timedelta(days=1)).date().isoformat()
        return {"allowed": False, "remaining": remaining, "requested": n,
                "deferred_until": tomorrow,
                "rule": "задача остаётся в очереди, не отбрасывается (ТЗ 6.3)"}
    s.update({"date": day, "spent": s["spent"] + n})
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(s))
    return {"allowed": True, "remaining": remaining - n}


def seed(spent: int, budget: int = 200000, today: str | None = None) -> None:
    """Эмуляция для дриллов: выставить счётчик дня в заданное состояние."""
    day = today or date.today().isoformat()
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps({"date": day, "spent": spent}))
