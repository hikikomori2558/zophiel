"""Платный решатель (2captcha-совместимый API). Выключен без ключа.

CAPTCHA_API_KEY=...            — включить
CAPTCHA_API_BASE=https://2captcha.com  — или совместимый (capmonster и др.)
Секреты только через env, в логи/таски не попадают.
"""

from __future__ import annotations

import asyncio
import os
import time
import urllib.parse
import urllib.request

from scraper_orchestration.captcha.base import CaptchaSolution

KIND_PARAM = {
    "recaptcha": "userrecaptcha",
    "hcaptcha": "hcaptcha",
}
POLL_INTERVAL = 5.0
POLL_TIMEOUT = 180.0


def _get(base: str, params: dict) -> dict:
    url = base.rstrip("/") + "/in.php?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=30) as r:
        return {"text": r.read().decode()}


class RemoteApiSolver:
    name = "remote_api"

    def __init__(self) -> None:
        self.key = os.getenv("CAPTCHA_API_KEY", "")
        self.base = os.getenv("CAPTCHA_API_BASE", "https://2captcha.com")

    def available(self) -> bool:
        return bool(self.key)

    async def solve_image(self, image_bytes: bytes) -> CaptchaSolution:
        import base64

        params = {
            "key": self.key,
            "method": "base64",
            "body": base64.b64encode(image_bytes).decode(),
            "json": 1,
        }
        return await self._submit_and_poll(params)

    async def solve_token(self, kind, site_key: str, page_url: str) -> CaptchaSolution:
        param = KIND_PARAM.get(kind.value)
        if param is None:
            return CaptchaSolution(ok=False, solver=self.name,
                                   detail=f"тип {kind.value} не поддерживается API")
        params = {
            "key": self.key,
            param: site_key,
            "pageurl": page_url,
            "json": 1,
        }
        return await self._submit_and_poll(params)

    async def _submit_and_poll(self, submit: dict) -> CaptchaSolution:
        def _call(base: str, params: dict):
            url = base.rstrip("/")
            if "in.php" not in url:
                url += "/in.php"
            full = url + "?" + urllib.parse.urlencode(params)
            with urllib.request.urlopen(full, timeout=30) as r:
                import json

                return json.loads(r.read().decode())

        try:
            resp = await asyncio.to_thread(_call, self.base, submit)
        except Exception as exc:
            return CaptchaSolution(ok=False, solver=self.name, detail=str(exc))
        if resp.get("status") != 1:
            return CaptchaSolution(ok=False, solver=self.name,
                                   detail=str(resp.get("request")))
        task_id = str(resp.get("request"))

        t0 = time.monotonic()
        while time.monotonic() - t0 < POLL_TIMEOUT:
            await asyncio.sleep(POLL_INTERVAL)
            try:
                res = await asyncio.to_thread(
                    _call,
                    self.base.replace("in.php", "") + "/res.php",
                    {"key": self.key, "action": "get", "id": task_id, "json": 1},
                )
            except Exception as exc:
                return CaptchaSolution(ok=False, solver=self.name, detail=str(exc))
            if res.get("status") == 1:
                token = str(res.get("request", ""))
                return CaptchaSolution(ok=True, token=token, solver=self.name)
            if res.get("request") != "CAPCHA_NOT_READY":
                return CaptchaSolution(ok=False, solver=self.name,
                                       detail=str(res.get("request")))
        return CaptchaSolution(ok=False, solver=self.name, detail="timeout")
