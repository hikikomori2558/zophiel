"""Я собираю ``WorkerRuntime`` из ``Settings``.

Единственная точка входа — ``from_settings_async``. Сначала я подключаю broker,
и только потом создаю circuit breaker, чтобы ``_require_client()`` не выбрасывал
``RuntimeError``.
"""

from __future__ import annotations

from scraper_orchestration.config import Settings
from scraper_orchestration.core.task_scope import target_scope_token
from scraper_orchestration.parsers.registry import build_worker
from scraper_orchestration.proxy.client import ProxyCoreClient
from scraper_orchestration.regional.catalog import (
    RegionalSourceCatalog,
    SourceRunState,
)
from scraper_orchestration.resilience.circuit_breaker import RedisDomainCircuitBreaker
from scraper_orchestration.resilience.rate_limiter import DomainRateLimiter
from scraper_orchestration.resilience.retry import RetryPolicy
from scraper_orchestration.resilience.target_authorization import TargetAuthorizer
from scraper_orchestration.storage.artifacts import LocalArtifactStore, S3ArtifactStore
from scraper_orchestration.transport.redis_queue import RedisOutputQueue
from scraper_orchestration.transport.redis_streams import RedisStreamsBroker
from scraper_orchestration.worker.health import WorkerHealthState
from scraper_orchestration.worker.runtime import WorkerRuntime, WorkerRuntimeConfig


class WorkerRuntimeFactory:
    """Собираю полностью подключённый ``WorkerRuntime`` из настроек приложения.

    Следует использовать ``from_settings_async``: это единственная асинхронная
    точка входа, гарантирующая порядок подключения broker → circuit breaker.
    """

    # ------------------------------------------------------------------
    # Публичная асинхронная точка входа
    # ------------------------------------------------------------------

    @classmethod
    async def from_settings_async(
        cls,
        settings: Settings,
        *,
        consumer_name: str | None = None,
    ) -> tuple[WorkerRuntime, RedisOutputQueue]:
        """Асинхронная фабрика — единая точка сборки графа зависимостей.

        Возвращаю ``(runtime, output_queue)``. Caller владеет жизненным циклом
        очереди и ОБЯЗАН вызвать ``await queue.close()`` при остановке.
        """
        queue = RedisOutputQueue(
            settings.redis_url,
            settings.redis_output_queue,
            settings.redis_output_mode,
            result_dedupe_ttl_seconds=settings.result_dedupe_ttl_seconds,
            stream_maxlen=settings.redis_output_maxlen,
        )
        await queue.connect()

        broker = cls._broker_from_settings(
            settings,
            consumer_name=consumer_name or settings.redis_consumer_name or "worker",
        )
        await broker.connect()  # ← сначала connect, чтобы _require_client() был безопасен

        circuit_breaker = None
        if settings.domain_circuit_breaker_enabled:
            circuit_breaker = RedisDomainCircuitBreaker(
                redis_client=broker._require_client(),
                failure_threshold=settings.domain_failure_threshold,
                cooldown_seconds=settings.domain_cooldown_seconds,
            )

        rate_limiter = cls._rate_limiter_from_settings(
            settings,
            redis_client=broker._require_client(),
        )

        artifact_store = cls._artifact_store_from_settings(settings)

        worker = build_worker(
            parser_type=settings.parser_type,
            output_queue=queue,
            max_retries=settings.worker_max_retries,
            target_authorizer=TargetAuthorizer(
                allowed_domains=settings.active_scan_allowed_domains,
                allowed_cidrs=settings.active_scan_allowed_cidrs,
            ),
            artifact_store=artifact_store,
        )

        runtime = WorkerRuntime(
            worker=worker,
            broker=broker,
            retry_policy=RetryPolicy(
                max_attempts=settings.task_max_attempts,
                base_delay_seconds=settings.task_retry_base_delay_seconds,
                max_delay_seconds=settings.task_retry_max_delay_seconds,
                jitter=settings.task_retry_jitter,
            ),
            config=cls._runtime_config_from_settings(settings),
            proxy_client=ProxyCoreClient(
                settings.proxy_core_management_url,
                token=settings.proxy_core_management_token,
            ),
            domain_circuit_breaker=circuit_breaker,
            rate_limiter=rate_limiter,
            artifact_store=artifact_store,
            health_state=WorkerHealthState(),
        )
        return runtime, queue

    # ------------------------------------------------------------------
    # Внутренние служебные функции
    # ------------------------------------------------------------------

    @staticmethod
    def _rate_limiter_from_settings(settings: Settings, *, redis_client):
        """Строю общий для replicas limiter с соблюдением паспортов источников.

        Общие pools парсеров сохраняют свой feature flag. Региональные profiles
        устроены иначе: ``requests_per_minute`` входит в проверенный контракт
        получения данных, поэтому глобальный convenience switch не вправе его
        отключать.
        """

        if settings.parser_type != "regional_source":
            if not settings.domain_rate_limiter_enabled:
                return None
            return DomainRateLimiter(
                redis_client=redis_client,
                default_rps=settings.domain_rate_limiter_default_rps,
                default_burst=settings.domain_rate_limiter_default_burst,
            )

        catalog = RegionalSourceCatalog.from_directory(
            settings.regional_source_catalog_dir
        )
        per_scope_rpm: dict[str, int] = {}
        for profile in catalog.profiles():
            if (
                profile.run_state != SourceRunState.ACTIVE
                or profile.endpoint_url is None
            ):
                continue
            scope = target_scope_token(str(profile.endpoint_url))
            current = per_scope_rpm.get(scope)
            per_scope_rpm[scope] = (
                profile.requests_per_minute
                if current is None
                else min(current, profile.requests_per_minute)
            )

        overrides: dict[str, float] = {}
        for scope, requests_per_minute in per_scope_rpm.items():
            overrides[scope] = requests_per_minute / 60.0
            overrides[f"{scope}:burst"] = 1.0
        return DomainRateLimiter(
            redis_client=redis_client,
            default_rps=1.0 / 60.0,
            default_burst=1.0,
            domain_overrides=overrides,
            key_prefix="rl:regional-source",
        )

    @staticmethod
    def _artifact_store_from_settings(settings: Settings):
        if not settings.artifact_capture_enabled:
            return None
        if settings.artifact_store_backend == "s3":
            if not settings.artifact_s3_bucket:
                raise ValueError("ARTIFACT_S3_BUCKET is required when ARTIFACT_STORE_BACKEND=s3")
            return S3ArtifactStore(
                bucket=settings.artifact_s3_bucket,
                endpoint_url=settings.artifact_s3_endpoint_url,
                region_name=settings.artifact_s3_region,
                access_key_id=settings.artifact_s3_access_key_id,
                secret_access_key=settings.artifact_s3_secret_access_key,
                server_side_encryption=settings.artifact_s3_server_side_encryption,
                sse_kms_key_id=settings.artifact_s3_sse_kms_key_id,
                prefix=settings.artifact_s3_prefix,
                max_bytes_per_artifact=settings.artifact_max_bytes_per_file,
            )
        return LocalArtifactStore(
            root_path=settings.artifact_store_path,
            max_bytes_per_artifact=settings.artifact_max_bytes_per_file,
        )

    @staticmethod
    def _broker_from_settings(settings: Settings, consumer_name: str) -> RedisStreamsBroker:
        task_stream = RedisStreamsBroker.parser_task_stream(
            settings.redis_task_stream,
            settings.parser_type,
        )
        return RedisStreamsBroker(
            redis_url=settings.redis_url,
            task_stream=task_stream,
            group_name=settings.redis_consumer_group,
            consumer_name=consumer_name,
            dlq_stream=settings.redis_dlq_stream,
            failed_stream=settings.redis_failed_stream,
            malformed_stream=settings.redis_malformed_stream,
            audit_stream=settings.redis_audit_stream,
            frontier_zset=settings.redis_frontier_zset,
            expired_stream=settings.redis_expired_stream,
            retry_zset=settings.redis_retry_zset,
            access_challenge_stream=settings.redis_access_challenge_stream,
            proxy_feedback_stream=settings.redis_proxy_feedback_stream,
            stream_maxlen=settings.redis_stream_maxlen,
            dlq_maxlen=settings.redis_dlq_maxlen,
            failed_maxlen=settings.redis_failed_maxlen,
            audit_maxlen=settings.redis_audit_maxlen,
            malformed_maxlen=settings.redis_malformed_maxlen,
            access_challenge_maxlen=settings.redis_access_challenge_maxlen,
            approval_signing_key=settings.approval_signing_key,
        )

    @staticmethod
    def _runtime_config_from_settings(settings: Settings) -> WorkerRuntimeConfig:
        return WorkerRuntimeConfig(
            concurrency=settings.worker_concurrency,
            poll_timeout_ms=settings.worker_poll_timeout_ms,
            heartbeat_interval_seconds=settings.worker_heartbeat_interval_seconds,
            task_timeout_seconds=settings.worker_task_timeout_seconds,
            pending_reclaim_min_idle_ms=settings.worker_pending_reclaim_min_idle_ms,
            pending_reclaim_count=settings.worker_pending_reclaim_count,
            task_lease_renew_interval_seconds=settings.worker_task_lease_renew_interval_seconds,
            redis_reconnect_base_delay_seconds=settings.worker_redis_reconnect_base_delay_seconds,
            redis_reconnect_max_delay_seconds=settings.worker_redis_reconnect_max_delay_seconds,
            require_proxy_ready=settings.worker_require_proxy_ready,
            proxy_check_interval_seconds=settings.worker_proxy_check_interval_seconds,
            min_proxy_active=settings.min_proxy_active,
            min_proxy_connect_capable=settings.min_proxy_connect_capable,
            min_proxy_success_rate=settings.min_proxy_success_rate,
            max_proxy_consecutive_failures=settings.max_proxy_consecutive_failures,
            domain_circuit_breaker_enabled=settings.domain_circuit_breaker_enabled,
            domain_failure_threshold=settings.domain_failure_threshold,
            domain_cooldown_seconds=settings.domain_cooldown_seconds,
            poison_pill_threshold=settings.worker_poison_pill_threshold,
            proxy_session_integration_enabled=settings.proxy_session_integration_enabled,
            access_challenge_ttl_seconds=settings.access_challenge_ttl_seconds,
        )
