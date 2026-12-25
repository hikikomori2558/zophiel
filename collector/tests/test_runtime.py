from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from scraper_orchestration.config import Settings
from scraper_orchestration.core.approval import approval_task_digest
from scraper_orchestration.core.contracts import (
    ApprovalBinding,
    ApprovalCapability,
    ProxyMode,
    ScrapeTask,
    WorkerMetrics,
)
from scraper_orchestration.core.exceptions import AccessChallengeRequiredError
from scraper_orchestration.core.task_scope import target_scope_token
from scraper_orchestration.transport.redis_streams import StreamTaskMessage
from scraper_orchestration.resilience.retry import RetryPolicy
from scraper_orchestration.worker.factory import WorkerRuntimeFactory
from scraper_orchestration.worker.runtime import WorkerRuntime, WorkerRuntimeConfig


UTC = timezone.utc


def test_sticky_proxy_session_header_is_disabled_by_default() -> None:
    task = ScrapeTask(
        target_url="https://example.com",
        parser_type="company_profile",
        proxy_mode=ProxyMode.STICKY,
        proxy_session_id="session_123",
    )

    updated = WorkerRuntime._with_proxy_session_header(task)

    assert updated is task
    assert "X-Proxy-Session" not in updated.headers


def test_sticky_proxy_session_header_can_be_explicitly_enabled() -> None:
    task = ScrapeTask(
        target_url="https://example.com",
        parser_type="company_profile",
        proxy_mode=ProxyMode.STICKY,
        proxy_session_id="session_123",
    )

    updated = WorkerRuntime._with_proxy_session_header(task, enabled=True)

    assert updated.headers["X-Proxy-Session"] == "session_123"
    assert task.headers == {}


def test_stateless_task_is_not_modified_with_proxy_session_header() -> None:
    task = ScrapeTask(target_url="https://example.com", parser_type="company_profile")

    updated = WorkerRuntime._with_proxy_session_header(task)

    assert updated is task


def test_runtime_factory_applies_proxy_feature_flags() -> None:
    settings = Settings(
        worker_require_proxy_ready=False,
        proxy_session_integration_enabled=True,
    )

    config = WorkerRuntimeFactory._runtime_config_from_settings(settings)

    assert config.require_proxy_ready is False
    assert config.proxy_session_integration_enabled is True


def test_regional_worker_enforces_catalog_rate_even_when_global_limiter_is_off() -> None:
    catalog_dir = Path(__file__).parents[1] / "config" / "regional_sources"
    settings = Settings(
        parser_type="regional_source",
        regional_source_catalog_dir=str(catalog_dir),
        domain_rate_limiter_enabled=False,
    )
    redis_client = object()

    limiter = WorkerRuntimeFactory._rate_limiter_from_settings(
        settings,
        redis_client=redis_client,
    )

    assert limiter is not None
    assert limiter._redis is redis_client
    kz_scope = target_scope_token("https://data.egov.kz/api/v4/gbd_ul/v1")
    assert limiter.domain_overrides[kz_scope] == pytest.approx(10 / 60)
    assert limiter.domain_overrides[f"{kz_scope}:burst"] == 1.0
    kg_scope = target_scope_token(
        "https://data.gov.kg/api/3/action/package_show"
    )
    assert limiter.domain_overrides[kg_scope] == pytest.approx(10 / 60)


def test_non_regional_worker_retains_global_rate_limiter_feature_flag() -> None:
    limiter = WorkerRuntimeFactory._rate_limiter_from_settings(
        Settings(parser_type="company_profile", domain_rate_limiter_enabled=False),
        redis_client=object(),
    )

    assert limiter is None


@pytest.mark.asyncio
async def test_runtime_does_not_release_session_when_integration_is_disabled() -> None:
    class DummyWorker:
        parser_type = "company_profile"
        metrics = WorkerMetrics(parser_type=parser_type)

    class DummyProxyClient:
        called = False

        async def release_session(self, _session_id: str) -> None:
            self.called = True

    proxy_client = DummyProxyClient()
    runtime = WorkerRuntime(
        worker=DummyWorker(),
        broker=object(),
        retry_policy=RetryPolicy(max_attempts=1),
        config=WorkerRuntimeConfig(proxy_session_integration_enabled=False),
        proxy_client=proxy_client,
    )
    task = ScrapeTask(
        target_url="https://example.com",
        parser_type="company_profile",
        proxy_mode=ProxyMode.STICKY,
        proxy_session_id="session_123",
    )

    await runtime._release_proxy_session(task)

    assert proxy_client.called is False


@pytest.mark.asyncio
async def test_runtime_parks_challenge_and_preserves_authorized_sticky_session() -> None:
    class ChallengeWorker:
        parser_type = "regional_source"
        metrics = WorkerMetrics(parser_type=parser_type)

        async def run(self, _task):
            raise AccessChallengeRequiredError(
                "captcha required",
                source_id="ua_nazk_declarations",
                challenge_type="captcha",
            )

        async def collect_failure_artifacts(self, _task, _exc):
            return []

    class ChallengeBroker:
        parked = []

        async def park_access_challenge(self, *, message_id, challenge):
            self.parked.append((message_id, challenge))

        async def refresh_task_lease(self, _message_id):
            return True

    class ProxyClient:
        released = []

        async def release_session(self, session_id):
            self.released.append(session_id)

    broker = ChallengeBroker()
    proxy_client = ProxyClient()
    runtime = WorkerRuntime(
        worker=ChallengeWorker(),
        broker=broker,
        retry_policy=RetryPolicy(max_attempts=3),
        config=WorkerRuntimeConfig(
            domain_circuit_breaker_enabled=False,
            proxy_session_integration_enabled=True,
            task_lease_renew_interval_seconds=60,
        ),
        proxy_client=proxy_client,
    )
    task = ScrapeTask(
        target_url="https://public-api.nazk.gov.ua/v2/documents/list",
        parser_type="regional_source",
        proxy_mode=ProxyMode.STICKY,
        proxy_session_id="session_authorized_1",
        payload={"source_id": "ua_nazk_declarations", "query": {}},
    )

    await runtime._handle_message(StreamTaskMessage("1-0", task))

    assert len(broker.parked) == 1
    _, challenge = broker.parked[0]
    assert challenge.source_id == "ua_nazk_declarations"
    assert challenge.challenge_type == "captcha"
    assert challenge.task.proxy_session_id == "session_authorized_1"
    assert proxy_client.released == []


def _task_with_approval() -> ScrapeTask:
    task = ScrapeTask(
        target_url="https://example.com/protected",
        parser_type="company_profile",
        payload={"query": "one"},
    )
    digest = approval_task_digest(task)
    return task.model_copy(
        update={
            "approval": ApprovalBinding(
                approval_id="approval-1",
                capability=ApprovalCapability.CHALLENGE_RESUME,
                task_digest=digest,
                expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        }
    )


@pytest.mark.asyncio
async def test_runtime_fails_closed_when_approval_claim_is_rejected() -> None:
    class GuardedWorker:
        parser_type = "company_profile"
        metrics = WorkerMetrics(parser_type=parser_type)
        ran = False

        async def run(self, _task):
            self.ran = True

        async def collect_failure_artifacts(self, _task, _exc):
            return []

    class ApprovalBroker:
        failures = []

        async def claim_task_approval(self, **_kwargs):
            return False

        async def move_to_dlq(self, *, message_id, failure):
            self.failures.append((message_id, failure))

        async def refresh_task_lease(self, _message_id):
            return True

    worker = GuardedWorker()
    broker = ApprovalBroker()
    runtime = WorkerRuntime(
        worker=worker,
        broker=broker,
        retry_policy=RetryPolicy(max_attempts=3),
        config=WorkerRuntimeConfig(
            domain_circuit_breaker_enabled=False,
            task_lease_renew_interval_seconds=60,
        ),
    )

    await runtime._handle_message(StreamTaskMessage("20-0", _task_with_approval()))

    assert worker.ran is False
    assert len(broker.failures) == 1
    message_id, failure = broker.failures[0]
    assert message_id == "20-0"
    assert failure.error_type == "ApprovalLeaseInvalidError"
    assert failure.retryable is False


@pytest.mark.asyncio
async def test_runtime_consumes_approval_before_guarded_worker_run() -> None:
    call_order = []

    class GuardedWorker:
        parser_type = "company_profile"
        metrics = WorkerMetrics(parser_type=parser_type)

        async def run(self, _task):
            call_order.append("run")

    class ApprovalBroker:
        async def claim_task_approval(self, **_kwargs):
            call_order.append("claim")
            return True

        async def publish_audit_event(self, event):
            call_order.append(event.action)
            return "audit-1"

        async def ack_task(self, _message):
            call_order.append("ack")

        async def refresh_task_lease(self, _message_id):
            return True

    runtime = WorkerRuntime(
        worker=GuardedWorker(),
        broker=ApprovalBroker(),
        retry_policy=RetryPolicy(max_attempts=3),
        config=WorkerRuntimeConfig(
            domain_circuit_breaker_enabled=False,
            task_lease_renew_interval_seconds=60,
        ),
    )

    await runtime._handle_message(StreamTaskMessage("21-0", _task_with_approval()))

    assert call_order == ["claim", "approval.consume", "run", "ack"]


@pytest.mark.asyncio
async def test_runtime_reparks_without_consuming_approval_when_rate_limited() -> None:
    class GuardedWorker:
        parser_type = "company_profile"
        metrics = WorkerMetrics(parser_type=parser_type)

        async def run(self, _task):
            raise AssertionError("worker must not run while rate limited")

        async def collect_failure_artifacts(self, _task, _exc):
            return []

    class DenyingRateLimiter:
        async def allows(self, _scope):
            return False

    class ApprovalBroker:
        claimed = False
        parked = []

        async def claim_task_approval(self, **_kwargs):
            self.claimed = True
            return True

        async def park_access_challenge(self, *, message_id, challenge):
            self.parked.append((message_id, challenge))

        async def refresh_task_lease(self, _message_id):
            return True

    broker = ApprovalBroker()
    runtime = WorkerRuntime(
        worker=GuardedWorker(),
        broker=broker,
        retry_policy=RetryPolicy(max_attempts=3),
        config=WorkerRuntimeConfig(
            domain_circuit_breaker_enabled=False,
            task_lease_renew_interval_seconds=60,
        ),
        rate_limiter=DenyingRateLimiter(),
    )

    await runtime._handle_message(StreamTaskMessage("22-0", _task_with_approval()))

    assert broker.claimed is False
    assert len(broker.parked) == 1
    message_id, challenge = broker.parked[0]
    assert message_id == "22-0"
    assert challenge.challenge_type == "rate_limit"
    assert challenge.task.approval is not None
