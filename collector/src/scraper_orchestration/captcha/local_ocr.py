"""Локальный OCR-решатель image-капчей (dddd, офлайн, $0).

Импорт тяжёлый (onnxruntime) — ленивый, кэш модели в модуле.
"""

from __future__ import annotations

import asyncio
from typing import Optional

from scraper_orchestration.captcha.base import CaptchaSolution

_ENGINE = None


def _engine():
    global _ENGINE
    if _ENGINE is None:
        import ddddocr  # pip install ddddocr

        _ENGINE = ddddocr.DdddOcr(show_ad=False)
    return _ENGINE


class LocalOcrSolver:
    name = "local_ocr"

    def available(self) -> bool:
        try:
            _engine()
            return True
        except Exception:
            return False

    async def solve_image(self, image_bytes: bytes) -> CaptchaSolution:
        def _run() -> str:
            return _engine().classification(image_bytes)

        try:
            text = await asyncio.to_thread(_run)
        except Exception as exc:
            return CaptchaSolution(ok=False, solver=self.name, detail=str(exc))
        text = (text or "").strip()
        if not text:
            return CaptchaSolution(ok=False, solver=self.name, detail="пусто")
        return CaptchaSolution(ok=True, text=text, solver=self.name)

    async def solve_token(self, kind, site_key: str, page_url: str) -> CaptchaSolution:
        return CaptchaSolution(ok=False, solver=self.name,
                               detail="OCR не решает токен-челленджи")
