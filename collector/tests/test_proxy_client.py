from __future__ import annotations

import pytest

from scraper_orchestration.core.contracts import ProxyReadiness
from scraper_orchestration.proxy.client import ProxyCoreClient, ProxyGate


@pytest.mark.asyncio
async def test_proxy_success_rate_is_normalized_from_percent(monkeypatch) -> None:
    client = ProxyCoreClient("http://proxy-core:8081")

    async def get_json(path: str, default=None):
        if path == "/ready":
            return {"ok": True, "active": 10, "connect_capable": 5}
        return {
            "server": {"total_requests": 20, "success_rate": 75.0},
            "recovery": {"consecutive_failures": 0},
        }

    monkeypatch.setattr(client, "_get_json", get_json)

    readiness = await client.readiness()

    assert readiness.success_rate == pytest.approx(0.75)


@pytest.mark.asyncio
async def test_zero_proxy_traffic_has_no_success_rate_gate(monkeypatch) -> None:
    client = ProxyCoreClient("http://proxy-core:8081")

    async def get_json(path: str, default=None):
        if path == "/ready":
            return {"ok": True, "active": 10, "connect_capable": 5}
        return {
            "server": {"total_requests": 0, "success_rate": 0.0},
            "recovery": {"consecutive_failures": 0},
        }

    monkeypatch.setattr(client, "_get_json", get_json)

    readiness = await client.readiness()

    assert readiness.success_rate is None


def test_low_percentage_is_not_mistaken_for_fraction() -> None:
    assert ProxyCoreClient._normalize_percentage(1.0) == pytest.approx(0.01)


@pytest.mark.asyncio
async def test_proxy_gate_allows_ready_pool_before_first_request() -> None:
    class ZeroTrafficClient:
        async def readiness(self) -> ProxyReadiness:
            return ProxyReadiness(
                ok=True,
                active=10,
                connect_capable=5,
                success_rate=None,
            )

    gate = ProxyGate(
        proxy_client=ZeroTrafficClient(),
        require_proxy_ready=True,
        check_interval_seconds=0,
        min_proxy_active=10,
        min_proxy_connect_capable=5,
        min_proxy_success_rate=0.60,
        max_proxy_consecutive_failures=10,
    )

    assert await gate.allows_new_work() is True
