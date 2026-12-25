from __future__ import annotations

from functools import lru_cache
from urllib.parse import urlsplit

from pydantic import Field, HttpUrl, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    redis_url: str = "redis://localhost:6379/0"
    redis_task_stream: str = "scraper:tasks"
    redis_output_queue: str = "scraped:validated"
    redis_output_mode: str = Field(default="streams", pattern="^(streams|lists)$")
    redis_output_maxlen: int | None = Field(default=100_000, ge=1)
    redis_dlq_stream: str = "scraper:dlq"
    redis_failed_stream: str = "scraper:failed"
    redis_malformed_stream: str = "scraper:malformed"
    redis_audit_stream: str = "scraper:audit"
    redis_frontier_zset: str = "scraper:frontier"
    redis_expired_stream: str = "scraper:expired"
    redis_retry_zset: str = "scraper:retry"
    redis_access_challenge_stream: str = "scraper:access-challenges"
    redis_proxy_feedback_stream: str = "proxy:feedback"
    redis_stream_maxlen: int | None = None
    redis_dlq_maxlen: int = 100_000
    redis_failed_maxlen: int = 500_000
    redis_audit_maxlen: int = 1_000_000
    redis_malformed_maxlen: int = 10_000
    redis_access_challenge_maxlen: int = Field(default=10_000, ge=1)
    redis_consumer_group: str = "scraper-workers"
    redis_consumer_name: str | None = None

    proxy_core_url: str = "http://127.0.0.1:8080"
    proxy_core_management_url: str = "http://127.0.0.1:8081"
    proxy_core_management_token: str | None = None
    tool_http_proxy_url: str | None = None
    tool_socks_proxy_url: str | None = None
    tool_additional_allowed_proxy_urls: str = ""
    proxy_session_integration_enabled: bool = False

    min_proxy_active: int = 10
    min_proxy_connect_capable: int = 5
    min_proxy_success_rate: float = Field(default=0.60, ge=0.0, le=1.0)
    max_proxy_consecutive_failures: int = 10

    worker_max_session_errors: int = 5
    parser_type: str = "company_profile"
    regional_source_catalog_dir: str = "config/regional_sources"
    worker_page_timeout: int = 30_000
    worker_max_retries: int = 2
    worker_concurrency: int = 2
    worker_poll_timeout_ms: int = 5_000
    worker_heartbeat_interval_seconds: float = 15.0
    worker_task_timeout_seconds: float = 240.0
    worker_pending_reclaim_min_idle_ms: int = 300_000
    worker_pending_reclaim_count: int = 10
    worker_task_lease_renew_interval_seconds: float = 60.0
    worker_health_server_enabled: bool = True
    worker_health_host: str = "0.0.0.0"
    worker_health_port: int = 8081
    worker_poison_pill_threshold: int = 3
    worker_redis_reconnect_base_delay_seconds: float = 1.0
    worker_redis_reconnect_max_delay_seconds: float = 30.0
    worker_require_proxy_ready: bool = True
    worker_proxy_check_interval_seconds: float = 10.0
    domain_circuit_breaker_enabled: bool = True
    domain_failure_threshold: int = 5
    domain_cooldown_seconds: float = 300.0
    domain_rate_limiter_enabled: bool = False
    domain_rate_limiter_default_rps: float = 2.0
    domain_rate_limiter_default_burst: float = 5.0
    admission_enabled: bool = True
    admission_max_task_stream_length: int = 100_000
    admission_max_tasks_per_domain: int = 10_000
    active_scan_allowed_domains: str = ""
    active_scan_allowed_cidrs: str = ""
    scheduler_enabled: bool = True
    scheduler_poll_interval_seconds: float = 1.0
    scheduler_batch_size: int = 100
    otel_enabled: bool = False
    otel_service_name: str = "scraper-orchestration-layer"
    otel_exporter_otlp_endpoint: str | None = None
    artifact_capture_enabled: bool = True
    artifact_store_backend: str = Field(default="local", pattern="^(local|s3)$")
    artifact_store_path: str = "/var/lib/scraper-orchestration/artifacts"
    artifact_s3_bucket: str | None = None
    artifact_s3_endpoint_url: str | None = None
    artifact_s3_region: str | None = None
    artifact_s3_access_key_id: str | None = None
    artifact_s3_secret_access_key: str | None = None
    artifact_s3_server_side_encryption: str | None = None
    artifact_s3_sse_kms_key_id: str | None = None
    artifact_s3_prefix: str = "scraper-artifacts"
    artifact_max_bytes_per_file: int = 5_000_000
    task_max_attempts: int = 3
    task_dedupe_ttl_seconds: int = 86_400
    result_dedupe_ttl_seconds: int = 604_800
    task_retry_base_delay_seconds: float = 5.0
    task_retry_max_delay_seconds: float = 300.0
    task_retry_jitter: bool = True
    access_challenge_ttl_seconds: int = Field(default=86_400, ge=300, le=604_800)
    approval_signing_key: str | None = None
    approval_request_ttl_seconds: int = Field(default=900, ge=60, le=3_600)
    approval_lease_max_ttl_seconds: int = Field(default=900, ge=60, le=3_600)
    supervisor_poll_interval_seconds: float = 10.0
    notification_webhook_url: HttpUrl | None = None

    api_host: str = "127.0.0.1"
    api_port: int = 8090
    api_token: str | None = None
    api_tokens: str | None = None

    @field_validator("tool_http_proxy_url", "tool_socks_proxy_url", mode="before")
    @classmethod
    def empty_proxy_url_is_none(cls, value):
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("approval_signing_key", mode="before")
    @classmethod
    def validate_approval_signing_key(cls, value):
        if value is None or not str(value).strip():
            return None
        normalized = str(value).strip()
        if len(normalized.encode("utf-8")) < 32:
            raise ValueError("APPROVAL_SIGNING_KEY must contain at least 32 bytes")
        return normalized

    @field_validator("tool_http_proxy_url")
    @classmethod
    def validate_tool_http_proxy_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        parsed = urlsplit(normalized)
        try:
            port = parsed.port
        except ValueError as exc:
            raise ValueError("TOOL_HTTP_PROXY_URL contains an invalid port") from exc
        if (
            parsed.scheme.lower() not in {"http", "https"}
            or not parsed.hostname
            or port is None
        ):
            raise ValueError(
                "TOOL_HTTP_PROXY_URL must be an http:// or https:// proxy URL with host:port"
            )
        return normalized

    @field_validator("tool_socks_proxy_url")
    @classmethod
    def validate_tool_socks_proxy_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        parsed = urlsplit(normalized)
        try:
            port = parsed.port
        except ValueError as exc:
            raise ValueError("TOOL_SOCKS_PROXY_URL contains an invalid port") from exc
        if (
            parsed.scheme.lower() not in {"socks4", "socks5"}
            or not parsed.hostname
            or port is None
        ):
            raise ValueError(
                "TOOL_SOCKS_PROXY_URL must use socks4:// or socks5:// with host:port"
            )
        return normalized

    @field_validator("tool_additional_allowed_proxy_urls", mode="before")
    @classmethod
    def validate_additional_tool_proxy_urls(cls, value) -> str:
        if value is None or not str(value).strip():
            return ""
        entries = [
            entry.strip()
            for entry in str(value).replace("\n", ";").split(";")
            if entry.strip()
        ]
        for entry in entries:
            parsed = urlsplit(entry)
            try:
                port = parsed.port
            except ValueError as exc:
                raise ValueError(
                    "TOOL_ADDITIONAL_ALLOWED_PROXY_URLS contains an invalid port"
                ) from exc
            if (
                parsed.scheme.lower()
                not in {"http", "https", "socks4", "socks5", "socks5h"}
                or not parsed.hostname
                or port is None
            ):
                raise ValueError(
                    "TOOL_ADDITIONAL_ALLOWED_PROXY_URLS entries must be proxy URLs with host:port"
                )
        return ";".join(dict.fromkeys(entries))

    @model_validator(mode="after")
    def validate_task_lease_settings(self) -> "Settings":
        renew_interval_ms = self.worker_task_lease_renew_interval_seconds * 1000
        task_timeout_ms = self.worker_task_timeout_seconds * 1000
        if renew_interval_ms >= task_timeout_ms:
            raise ValueError(
                "WORKER_TASK_LEASE_RENEW_INTERVAL_SECONDS must be lower than "
                "WORKER_TASK_TIMEOUT_SECONDS."
            )
        if task_timeout_ms >= self.worker_pending_reclaim_min_idle_ms:
            raise ValueError(
                "WORKER_TASK_TIMEOUT_SECONDS must be lower than "
                "WORKER_PENDING_RECLAIM_MIN_IDLE_MS."
            )
        if renew_interval_ms >= self.worker_pending_reclaim_min_idle_ms:
            raise ValueError(
                "WORKER_TASK_LEASE_RENEW_INTERVAL_SECONDS must be lower than "
                "WORKER_PENDING_RECLAIM_MIN_IDLE_MS."
            )
        return self

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()
