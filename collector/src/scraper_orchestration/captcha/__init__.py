"""Капча-инструментарий zophiel-collector.

Три пути решения, от бесплатного к платному:
  local_ocr    — dddd OCR офлайн (простые image-капчи), $0
  turnstile    — камуфляж-браузер против managed-челленджей CF/hCaptcha, $0
  remote_api   — 2captcha-совместимый сервис (ключ в env, без ключа выключен)

Выбор делает resolver по типу челленджа. Секреты только через env.
"""

from scraper_orchestration.captcha.base import (
    CaptchaKind,
    CaptchaSolution,
    CaptchaSolver,
    solve,
    solver_status,
)

__all__ = [
    "CaptchaKind",
    "CaptchaSolution",
    "CaptchaSolver",
    "solve",
    "solver_status",
]
