from __future__ import annotations

import time
from typing import Any

import aiohttp
import structlog

from scraper_orchestration.core.contracts import ProxyReadiness


class ProxyCoreClient:
    def __init__(
        self,
        management_url: str,
        *,
        token: str | None = None,
        timeout_seconds: float = 5.0,
    ) -> None:
        self.management_url = management_url.rstrip("/")
        self.token = token
        self.timeout_seconds = timeout_seconds

    async def readiness(self) -> ProxyReadiness:
        ready = await self._get_json("/ready")
        stats = await self._get_json("/stats", default={})

        pool = stats.get("pool", {}) if isinstance(stats, dict) else {}
        server = stats.get("server", {}) if isinstance(stats, dict) else {}
        recovery = stats.get("recovery", {}) if isinstance(stats, dict) else {}
        total_requests = self._optional_int(server.get("total_requests"))
        success_rate = None
        if total_requests != 0:
            success_rate = self._normalize_percentage(
                ready.get("server_success_rate", server.get("success_rate"))
            )

        return ProxyReadiness(
            ok=bool(ready.get("ok", False)),
            active=int(ready.get("active", pool.get("active", 0)) or 0),
            connect_capable=int(
                ready.get("connect_capable", pool.get("connect_capable", 0)) or 0
            ),
            success_rate=success_rate,
            consecutive_failures=int(recovery.get("consecutive_failures", 0) or 0),
            raw={"ready": ready, "stats": stats},
        )

    async def release_session(self, session_id: str) -> None:
        headers = {}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        timeout = aiohttp.ClientTimeout(total=self.timeout_seconds)
        async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
            async with session.delete(
                f"{self.management_url}/api/sessions/{session_id}"
            ) as response:
                if response.status == 404:
                    return
                response.raise_for_status()

    async def _get_json(self, path: str, default: dict[str, Any] | None = None) -> dict[str, Any]:
        headers = {}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        try:
            timeout = aiohttp.ClientTimeout(total=self.timeout_seconds)
            async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
                async with session.get(f"{self.management_url}{path}") as response:
                    response.raise_for_status()
                    payload = await response.json()
                    return payload if isinstance(payload, dict) else {}
        except Exception:
            if default is not None:
                return default
            raise

    @staticmethod
    def _optional_float(value: Any) -> float | None:
        if value is None:
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    @classmethod
    def _normalize_percentage(cls, value: Any) -> float | None:
        """Привожу процентный контракт proxy-core 0..100 к диапазону 0..1."""

        parsed = cls._optional_float(value)
        if parsed is None or parsed < 0 or parsed > 100:
            return None
        return parsed / 100.0

    @staticmethod
    def _optional_int(value: Any) -> int | None:
        if value is None:
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None


class ProxyGate:
    """Решаю, может ли worker брать новую работу с учётом готовности proxy."""

    def __init__(
        self,
        *,
        proxy_client: ProxyCoreClient | None,
        require_proxy_ready: bool,
        check_interval_seconds: float,
        min_proxy_active: int,
        min_proxy_connect_capable: int,
        min_proxy_success_rate: float,
        max_proxy_consecutive_failures: int,
    ) -> None:
        self.proxy_client = proxy_client
        self.require_proxy_ready = require_proxy_ready
        self.check_interval_seconds = check_interval_seconds
        self.min_proxy_active = min_proxy_active
        self.min_proxy_connect_capable = min_proxy_connect_capable
        self.min_proxy_success_rate = min_proxy_success_rate
        self.max_proxy_consecutive_failures = max_proxy_consecutive_failures
        self._last_check_at = 0.0
        self._ready = not require_proxy_ready
        self._consecutive_failures: int = 0
        self.log = structlog.get_logger(self.__class__.__name__)

    async def allows_new_work(self) -> bool:
        if not self.require_proxy_ready or self.proxy_client is None:
            return True
        now = time.monotonic()
        if now - self._last_check_at < self.check_interval_seconds:
            return self._ready
        self._last_check_at = now
        try:
            readiness = await self.proxy_client.readiness()
            self._ready = (
                readiness.ok
                and readiness.active >= self.min_proxy_active
                and readiness.connect_capable >= self.min_proxy_connect_capable
                and (
                    readiness.success_rate is None
                    or readiness.success_rate >= self.min_proxy_success_rate
                )
                and readiness.consecutive_failures < self.max_proxy_consecutive_failures
            )
            if self._ready:
                self._consecutive_failures = 0
            else:
                self._consecutive_failures += 1
                self.log.warning(
                    "proxy_gate_blocked",
                    ok=readiness.ok,
                    active=readiness.active,
                    connect_capable=readiness.connect_capable,
                    success_rate=readiness.success_rate,
                    proxy_consecutive_failures=readiness.consecutive_failures,
                    gate_consecutive_failures=self._consecutive_failures,
                )
        except Exception as exc:
            self._ready = False
            self._consecutive_failures += 1
            self.log.warning(
                "proxy_gate_check_failed",
                error=str(exc),
                error_type=type(exc).__name__,
                consecutive_failures=self._consecutive_failures,
            )
        return self._ready
