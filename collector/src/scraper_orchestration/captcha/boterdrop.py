"""Boterdrop-Solver — локальный солвер Turnstile/cf_clearance/AWS-WAF/reCAPTCHA v3.

Upstream: tools/boterdrop (najibyahya/Boterdrop-Solver, MIT), FastAPI+Camoufox.
Запуск как сервис пула (docker/boterdrop.Dockerfile, порт из BOTERDROP_PORT).
Адаптер — чистый HTTP-клиент: submit -> poll /result.

Включается env BOTERDROP_URL=http://127.0.0.1:64503
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import urllib.parse
import urllib.request
from typing import Optional

from scraper_orchestration.captcha.base import CaptchaSolution

POLL_INTERVAL = 2.0
POLL_TIMEOUT = 120.0


def _base() -> str:
    return os.getenv("BOTERDROP_URL", "").rstrip("/")


def _get(url: str, timeout: float = 30.0) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode())


class BoterdropSolver:
    name = "boterdrop"

    def available(self) -> bool:
        if not _base():
            return False
        try:
            doc = _get(_base() + "/openapi.json", timeout=5)
            return bool(doc.get("paths"))
        except Exception:
            return False

    # --- общий пайплайн submit/poll ---
    async def _submit_poll(self, path: str, params: dict,
                           token_field: str) -> CaptchaSolution:
        base = _base()
        qs = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        try:
            r = await asyncio.to_thread(_get, f"{base}{path}?{qs}")
        except Exception as exc:
            return CaptchaSolution(ok=False, solver=self.name, detail=str(exc))
        task_id = r.get("task_id")
        if not task_id:
            return CaptchaSolution(ok=False, solver=self.name,
                                   detail=str(r.get("error") or r))
        t0 = time.monotonic()
        while time.monotonic() - t0 < POLL_TIMEOUT:
            await asyncio.sleep(POLL_INTERVAL)
            try:
                res = await asyncio.to_thread(
                    _get, f"{base}/result?id={urllib.parse.quote(task_id)}")
            except Exception as exc:
                return CaptchaSolution(ok=False, solver=self.name, detail=str(exc))
            status = res.get("status")
            if status in ("process",):
                continue
            if status == "success":
                token = res.get(token_field) or res.get("token") or res.get("value")
                if not token:
                    token = res.get("solution", {}).get(token_field) \
                        if isinstance(res.get("solution"), dict) else None
                extra = ""
                if res.get("user_agent"):
                    extra = f"; UA для cookie-режима: {res['user_agent'][:60]}"
                return CaptchaSolution(ok=bool(token), token=token,
                                       solver=self.name,
                                       detail=f"{res.get('message', '')}{extra}"
                                       if not token else extra.strip("; "))
            return CaptchaSolution(ok=False, solver=self.name,
                                   detail=str(res.get("error") or res.get("message")
                                              or status))
        return CaptchaSolution(ok=False, solver=self.name, detail="timeout")

    # --- интерфейс CaptchaSolver ---
    async def solve_image(self, image_bytes: bytes) -> CaptchaSolution:
        return CaptchaSolution(ok=False, solver=self.name,
                               detail="boterdrop не решает image-капчи")

    async def solve_token(self, kind, site_key: str,
                          page_url: str) -> CaptchaSolution:
        if not page_url:
            return CaptchaSolution(ok=False, solver=self.name, detail="нет page_url")
        if kind.value == "turnstile":
            if not site_key:
                return CaptchaSolution(ok=False, solver=self.name,
                                       detail="turnstile требует sitekey")
            return await self._submit_poll(
                "/turnstile",
                {"url": page_url, "sitekey": site_key},
                token_field="token")
        if kind.value == "recaptcha":
            return await self._submit_poll(
                "/recaptchaV3",
                {"url": page_url, "sitekey": site_key or "",
                 "action": "submit"},
                token_field="token")
        return CaptchaSolution(ok=False, solver=self.name,
                               detail=f"тип {kind.value} не поддерживается")

    # --- cookie-режимы (расширение интерфейса) ---
    async def solve_clearance(self, page_url: str,
                              timeout_s: int = 45) -> CaptchaSolution:
        """cf_clearance cookie + согласованный User-Agent."""
        res = await self._submit_poll(
            "/clearance", {"url": page_url, "timeout": timeout_s},
            token_field="cf_clearance")
        return res

    async def solve_aws_token(self, page_url: str,
                              timeout_s: int = 45) -> CaptchaSolution:
        """aws-waf-token cookie."""
        return await self._submit_poll(
            "/aws-token", {"url": page_url, "timeout": timeout_s},
            token_field="aws_waf_token")
