"""Turnstile/hCaptcha-managed через камуфляж-браузер (бесплатно).

Managed-челленджи Cloudflare/hCaptcha в подавляющем большинстве проходят
в консистентном браузерном окружении (не-headless-признаки, человеческая
задержка). Решатель дергает /fetch пула camoufox-контейнеров
(CAMOUFOX_POOL_URLS, пример: http://127.0.0.1:64501,...) с ожиданием
токена в HTML/cookies. Пул ведёт scripts/camoufox_pool.py.
"""

from __future__ import annotations

import asyncio
import json
import os
import urllib.request

from scraper_orchestration.captcha.base import CaptchaSolution

TIMEOUT = 45.0


def _pool_urls() -> list[str]:
    raw = os.getenv("CAMOUFOX_POOL_URLS", "")
    return [u.strip().rstrip("/") for u in raw.split(",") if u.strip()]


def _fetch_via_pool(url: str, wait_s: float) -> dict:
    target = _pool_urls()[0]
    body = json.dumps({"url": url, "wait_s": wait_s,
                       "wait_token": True}).encode()
    req = urllib.request.Request(
        target + "/fetch", data=body,
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=TIMEOUT + 20) as r:
        return json.loads(r.read().decode())


class CamoufoxTurnstileSolver:
    name = "camoufox_turnstile"

    def available(self) -> bool:
        return bool(_pool_urls())

    async def solve_image(self, image_bytes: bytes) -> CaptchaSolution:
        return CaptchaSolution(ok=False, solver=self.name,
                               detail="браузер не решает image-капчи")

    async def solve_token(self, kind, site_key: str, page_url: str) -> CaptchaSolution:
        if not page_url:
            return CaptchaSolution(ok=False, solver=self.name, detail="нет page_url")
        try:
            res = await asyncio.to_thread(_fetch_via_pool, page_url, 12.0)
        except Exception as exc:
            return CaptchaSolution(ok=False, solver=self.name, detail=str(exc))
        if res.get("chall_solved") and res.get("token"):
            return CaptchaSolution(ok=True, token=res["token"], solver=self.name)
        return CaptchaSolution(
            ok=False, solver=self.name,
            detail=f"страница {res.get('status')}, челлендж не прошёл сам")
