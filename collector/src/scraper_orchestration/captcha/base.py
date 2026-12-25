"""Интерфейс решателей капчи + маршрутизация по типу."""

from __future__ import annotations

import os
from dataclasses import dataclass
from enum import Enum
from typing import Optional, Protocol


class CaptchaKind(str, Enum):
    IMAGE = "image"            # простая картинка-текст
    TURNSTILE = "turnstile"    # Cloudflare managed/invisible
    HCAPTCHA = "hcaptcha"
    RECAPTCHA = "recaptcha"
    RATE_LIMIT = "rate_limit"  # не капча: пауза/смена личности


@dataclass(frozen=True)
class CaptchaSolution:
    ok: bool
    text: Optional[str] = None       # ответ image-капчи
    token: Optional[str] = None      # ответ turnstile/hcaptcha/recaptcha
    solver: str = "none"
    detail: str = ""


class CaptchaSolver(Protocol):
    name: str

    def available(self) -> bool: ...

    async def solve_image(self, image_bytes: bytes) -> CaptchaSolution: ...

    async def solve_token(
        self, kind: CaptchaKind, site_key: str, page_url: str
    ) -> CaptchaSolution: ...


def _local_ocr() -> Optional[CaptchaSolver]:
    try:
        from scraper_orchestration.captcha.local_ocr import LocalOcrSolver

        return LocalOcrSolver()
    except Exception:
        return None


def _remote() -> Optional[CaptchaSolver]:
    from scraper_orchestration.captcha.remote_api import RemoteApiSolver

    s = RemoteApiSolver()
    return s if s.available() else None


def _boterdrop() -> Optional[CaptchaSolver]:
    from scraper_orchestration.captcha.boterdrop import BoterdropSolver

    s = BoterdropSolver()
    return s if s.available() else None


def _turnstile() -> Optional[CaptchaSolver]:
    from scraper_orchestration.captcha.turnstile import CamoufoxTurnstileSolver

    s = CamoufoxTurnstileSolver()
    return s if s.available() else None


def solver_status() -> dict[str, bool]:
    """Что доступно прямо сейчас (для /collect статуса и TG)."""
    out = {}
    for factory in (_local_ocr, _turnstile, _boterdrop, _remote):
        s = factory()
        out[s.name if s else "?"] = bool(s and s.available())
    return {k: v for k, v in out.items() if k != "?"}


async def solve(
    kind: CaptchaKind,
    *,
    image_bytes: bytes | None = None,
    site_key: str = "",
    page_url: str = "",
) -> CaptchaSolution:
    """Маршрут: image -> OCR (локально) или remote; токен-челленджи ->
    camoufox-stealth, затем remote (если ключ). rate_limit не решаем капчей."""
    if kind == CaptchaKind.RATE_LIMIT:
        return CaptchaSolution(ok=False, solver="none",
                               detail="rate_limit решается паузой/ротацией личности")

    if kind == CaptchaKind.IMAGE and image_bytes:
        for factory in (_local_ocr, _remote):
            s = factory()
            if s and s.available():
                res = await s.solve_image(image_bytes)
                if res.ok:
                    return res
        return CaptchaSolution(ok=False, solver="none", detail="нет решателя image")

    last = ""
    for factory in (_turnstile, _boterdrop, _remote):
        s = factory()
        if s and s.available():
            res = await s.solve_token(kind, site_key, page_url)
            if res.ok:
                return res
            last = f"{s.name}: {res.detail or 'не решил'}; "
    return CaptchaSolution(ok=False, solver="none",
                           detail=f"все решатели отказали: {last}"
                           if last else f"нет решателя для {kind.value}")
