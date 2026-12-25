#!/usr/bin/env python3
"""Fetch-сервис внутри camoufox-контейнера.

POST /fetch {url, wait_s, wait_token} -> {status, html, token, chall_solved, meta}
Каждый запрос — свежий человечный контекст: случайный отпечаток из seed-пула
контейнера, задержки, viewport. Слушает :8000, healthcheck на /health.
"""
from __future__ import annotations

import asyncio
import os
import random
import time
from typing import Optional

from fastapi import FastAPI
from pydantic import BaseModel, Field

APP = FastAPI()
STARTED = time.time()
REQUESTS_OK = 0
REQUESTS_FAIL = 0

TOKEN_PROBES = (
    "cf-turnstile-response",
    "g-recaptcha-response",
    "h-captcha-response",
)


import ipaddress
import socket
from urllib.parse import urlparse

def _is_private_host(host: str) -> bool:
    """П.10 ревью: блок приватных/loopback/tailnet адресов на каждом fetch."""
    try:
        infos = socket.getaddrinfo(host, None)
    except Exception:
        return True  # неразрешимый хост — блок
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast):
            return True
        if ip in ipaddress.ip_network('100.64.0.0/10'):  # tailnet CGNAT
            return True
    return False


class FetchReq(BaseModel):
    url: str
    wait_s: float = Field(default=8.0, ge=0.5, le=45.0)
    wait_token: bool = False
    screenshot: bool = False


def _human_delay() -> None:
    time.sleep(random.uniform(0.25, 1.1))


async def _camoufox_fetch(req: FetchReq) -> dict:
    from camoufox.async_api import AsyncCamoufox

    async with AsyncCamoufox(
        headless=True,
        humanize=True,
        i_know_what_im_doing=True,
    ) as browser:
        page = await browser.new_page(
            viewport={"width": random.randint(1180, 1600),
                      "height": random.randint(720, 1000)},
            locale=random.choice(["en-US", "en-GB", "ru-RU"]),
        )
        _human_delay()
        status = 0
        err = ""
        try:
            resp = await page.goto(req.url, wait_until="domcontentloaded",
                                   timeout=35_000)
            status = resp.status if resp else 0
        except Exception as exc:
            # фиды часто отдаются как attachment -> "Download is starting":
            # навигация не нужна, тело возьмём через APIRequestContext ниже
            err = str(exc)[:200]
        await page.wait_for_timeout(int(req.wait_s * 1000))
        token: Optional[str] = None
        if req.wait_token:
            for probe in TOKEN_PROBES:
                try:
                    token = await page.eval_on_selector(
                        f"input[name='{probe}']", "el => el && el.value")
                except Exception:
                    token = None
                if token:
                    break
        html = await page.content()
        head = html[:300].lstrip().lower()
        looks_feed = (head.startswith("<?xml") or head.startswith("<rss")
                      or head.startswith("<feed"))
        if len(html) < 400 or not looks_feed:
            # сырой ответ в том же контексте: фид-как-download, XML-обёртка,
            # пустой рендер (SPA)
            try:
                api = await page.context.request.get(req.url, timeout=30_000)
                if api.status >= 400 or not looks_feed:
                    if api.status >= 400 and len(html) >= 400:
                        pass  # рендер содержательнее ошибки — оставляем html
                    else:
                        status = api.status
                        raw = (await api.text())[:2_000_000]
                        raw_head = raw[:300].lstrip().lower()
                        if (raw_head.startswith("<?xml")
                                or raw_head.startswith("<rss")
                                or raw_head.startswith("<feed")
                                or len(html) < 400):
                            html = raw
            except Exception as exc:
                err = err or str(exc)[:200]
        chall = _looks_solved(status, html, token)
        meta = {"final_url": page.url, "title": await page.title()}
        if req.screenshot:
            try:
                meta["screenshot_b64"] = (await page.screenshot(
                    type="jpeg", quality=60)).decode("latin1", "ignore")[:200_000]
            except Exception:
                pass
        await page.close()
        meta["error"] = err
        return {"status": status, "html": html[:2_000_000], "token": token,
                "chall_solved": chall, "meta": meta}


def _looks_solved(status: int, html: str, token: Optional[str]) -> bool:
    if token:
        return True
    if status in (403, 429):
        return False
    low = html[:4000].lower()
    return not any(m in low for m in (
        "verify you are human", "cf-chl", "attention required",
        "checking your browser", "g-recaptcha", "hcaptcha"))
    # title-эвристику не тянем: страница может легитимно содержать слова


@APP.post("/fetch")
async def fetch(req: FetchReq):
    global REQUESTS_OK, REQUESTS_FAIL
    # П.10 ревью: блок приватных/loopback/tailnet адресов до любого запроса
    host = urlparse(req.url).hostname or ""
    if _is_private_host(host):
        return {"status": 0, "html": "", "token": None, "chall_solved": False,
                "meta": {"error": "private_address_blocked", "host": host},
                "latency_ms": 0}
    t0 = time.time()
    try:
        res = await asyncio.wait_for(_camoufox_fetch(req), timeout=60.0)
    except Exception as exc:
        REQUESTS_FAIL += 1
        return {"status": 0, "html": "", "token": None, "chall_solved": False,
                "meta": {"error": str(exc)[:200]},
                "latency_ms": int((time.time() - t0) * 1000)}
    if res["status"] and res["status"] < 500:
        REQUESTS_OK += 1
    else:
        REQUESTS_FAIL += 1
    res["latency_ms"] = int((time.time() - t0) * 1000)
    return res


@APP.get("/health")
async def health():
    return {"ok": True, "uptime_s": int(time.time() - STARTED),
            "requests_ok": REQUESTS_OK, "requests_fail": REQUESTS_FAIL,
            "fingerprint_seed": os.getenv("FINGERPRINT_SEED", "?")}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(APP, host="0.0.0.0", port=int(os.getenv("PORT", "8000")),
                log_level="warning")
