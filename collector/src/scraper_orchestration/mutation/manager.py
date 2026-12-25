"""Менеджер стратегий парсинга: эскалация/деэскалация и мутации.

Лестница уровней (по нарастанию стойкости):
  0 direct        — как есть, обычный fetch
  1 proxy         — через одобренный SOCKS/HTTP-прокси (обход гео-блоков)
  2 camoufox      — камуфляж-браузер из пула (обход бот-стен/JS)
  3 camoufox_captcha — camoufox + решатель капчи (последняя ступень)

Состояние per-source в json: уровень, счётчики, что сработало.
Правила:
  challenge/403/429 -> escalate() (не выше 3)
  N успехов подряд (SUCCESS_DEESCALATE, default 20) -> de-escalate
Мутации: на уровне >=2 каждый запрос получает случайный UA из пула
и свежий отпечаток контейнера; на уровне 1 — джиттер задержки.
Идемпотентен, состояние переживает перезапуски.
"""

from __future__ import annotations

import json
import random
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

LEVELS = ["direct", "proxy", "camoufox", "camoufox_captcha"]
SUCCESS_DEESCALATE = 20

UA_POOL = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:129.0) Gecko/20100101 Firefox/129.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
]


@dataclass
class SourceState:
    level: int = 0
    success_streak: int = 0
    challenges: int = 0
    last_escalation: Optional[str] = None
    last_success: Optional[str] = None
    history: list = field(default_factory=list)

    def snap(self, event: str) -> dict:
        return {"event": event, "level": self.level, "ts":
                time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}


class MutationManager:
    def __init__(self, state_path: str | Path, *, proxy_url: str | None = None,
                 pool_urls: list[str] | None = None):
        self.state_path = Path(state_path)
        self.proxy_url = proxy_url
        self.pool_urls = pool_urls or []
        self._states: dict[str, SourceState] = {}
        self._load()

    # --- persistence ---
    def _load(self) -> None:
        if self.state_path.exists():
            try:
                raw = json.loads(self.state_path.read_text())
                self._states = {k: SourceState(**v) for k, v in raw.items()}
            except Exception:
                self._states = {}

    def save(self) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(
            {k: asdict(v) for k, v in self._states.items()},
            ensure_ascii=False, indent=1))
        tmp.replace(self.state_path)

    def state(self, source_id: str) -> SourceState:
        if source_id not in self._states:
            self._states[source_id] = SourceState()
        return self._states[source_id]

    # --- transitions ---
    def escalate(self, source_id: str, reason: str) -> int:
        st = self.state(source_id)
        st.challenges += 1
        st.success_streak = 0
        if st.level < len(LEVELS) - 1:
            st.level += 1
        st.last_escalation = reason
        st.history.append(st.snap(f"escalate:{reason}"))
        st.history = st.history[-50:]
        self.save()
        return st.level

    def report_success(self, source_id: str) -> None:
        st = self.state(source_id)
        st.success_streak += 1
        st.last_success = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        if st.level > 0 and st.success_streak >= SUCCESS_DEESCALATE:
            st.level -= 1
            st.history.append(st.snap("de-escalate"))
        self.save()

    def level_name(self, source_id: str) -> str:
        return LEVELS[self.state(source_id).level]

    # --- мутации запроса ---
    def mutation_for(self, source_id: str) -> dict:
        """Параметры запроса на текущем уровне (мутация личности)."""
        st = self.state(source_id)
        out: dict = {"level": LEVELS[st.level], "user_agent": random.choice(UA_POOL)}
        if st.level >= 1 and self.proxy_url:
            out["proxy_url"] = self.proxy_url
        if st.level >= 2:
            if self.pool_urls:
                out["camoufox_url"] = random.choice(self.pool_urls)
            out["humanize"] = True
        if st.level >= 3:
            out["solve_captcha"] = True
        return out

    def summary(self) -> dict:
        by_level: dict[str, int] = {}
        for st in self._states.values():
            by_level[LEVELS[st.level]] = by_level.get(LEVELS[st.level], 0) + 1
        return {"sources": len(self._states), "by_level": by_level}
