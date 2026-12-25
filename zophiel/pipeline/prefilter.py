"""Правило-ориентированный префильтр (ТЗ 3.3): tier-1 whitelist, include/exclude словарь."""

from __future__ import annotations

import re
from typing import List, Tuple


class Prefilter:
    def __init__(self, keywords_cfg: dict):
        self.version = keywords_cfg.get("version", 0)
        self.include: List[re.Pattern] = [
            re.compile(p, re.IGNORECASE) for p in keywords_cfg.get("include", [])
        ]
        self.exclude: List[re.Pattern] = [
            re.compile(p, re.IGNORECASE) for p in keywords_cfg.get("exclude", [])
        ]

    def decide(self, title: str, body: str, tier: int) -> Tuple[bool, str]:
        """Возвращает (прошёл?, причина). Причина сохраняется в items.prefilter_reason."""
        if tier == 1:
            return True, "tier1"
        text = (title or "") + "\n" + (body or "")
        for rx in self.exclude:
            m = rx.search(text)
            if m:
                return False, "blocked:" + rx.pattern
        hits = [rx.pattern for rx in self.include if rx.search(text)]
        if hits:
            return True, "kw:" + ",".join(hits[:3])
        return False, "no_keyword"
