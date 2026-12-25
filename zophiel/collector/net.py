"""HTTP-обвязка: единый клиент, retry с экспоненциальной задержкой (ТЗ 3.1.4, 5.2)."""

from __future__ import annotations

import time
from typing import Iterable, Optional

import httpx

# браузерный UA: публичные RSS за Cloudflare/Akamai отдают 403 не-браузерным агентам
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")


class FetchError(Exception):
    pass


def build_client(cfg: dict) -> httpx.Client:
    c = cfg["collector"]
    return httpx.Client(
        timeout=float(c.get("timeout_s", 30)),
        headers={"User-Agent": UA, "Accept": "*/*"},
        follow_redirects=True,
    )


def fetch_url(
    client: httpx.Client,
    url: str,
    *,
    params: Optional[dict] = None,
    headers: Optional[dict] = None,
    accept: Iterable[int] = (200,),
    retries: int = 5,
    backoff_base: float = 2.0,
) -> httpx.Response:
    """GET с ретраями. 429/5xx и сетевые ошибки — повторяются; остальные статусы — сразу ошибка."""
    accept_set = set(accept)
    last_err: Optional[str] = None
    for attempt in range(retries):
        try:
            resp = client.get(url, params=params, headers=headers)
            if resp.status_code in accept_set:
                return resp
            if resp.status_code == 429 or resp.status_code >= 500:
                last_err = f"HTTP {resp.status_code} for {url}"
            else:
                raise FetchError(f"HTTP {resp.status_code} for {url}")
        except httpx.HTTPError as e:
            last_err = f"{type(e).__name__}: {e} for {url}"
        if attempt < retries - 1:
            time.sleep(backoff_base ** attempt * 0.5)
    raise FetchError(last_err or f"fetch failed for {url}")
