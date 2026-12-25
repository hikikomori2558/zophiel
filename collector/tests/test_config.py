from __future__ import annotations

import pytest

from scraper_orchestration.config import Settings


def test_task_lease_interval_must_be_below_reclaim_idle_window() -> None:
    with pytest.raises(ValueError):
        Settings(
            worker_task_lease_renew_interval_seconds=300,
            worker_pending_reclaim_min_idle_ms=300_000,
        )


def test_task_timeout_must_be_below_reclaim_idle_window() -> None:
    with pytest.raises(ValueError):
        Settings(
            worker_task_timeout_seconds=300,
            worker_pending_reclaim_min_idle_ms=300_000,
        )


def test_task_lease_interval_must_be_below_task_timeout() -> None:
    with pytest.raises(ValueError):
        Settings(
            worker_task_lease_renew_interval_seconds=240,
            worker_task_timeout_seconds=240,
            worker_pending_reclaim_min_idle_ms=300_000,
        )


def test_default_task_lease_settings_are_valid() -> None:
    settings = Settings()

    assert settings.worker_task_timeout_seconds * 1000 < settings.worker_pending_reclaim_min_idle_ms
    assert (
        settings.worker_task_lease_renew_interval_seconds * 1000
        < settings.worker_task_timeout_seconds * 1000
    )


def test_default_otel_settings_are_disabled() -> None:
    settings = Settings()

    assert settings.otel_enabled is False
    assert settings.otel_service_name == "scraper-orchestration-layer"
    assert settings.otel_exporter_otlp_endpoint is None


def test_otel_settings_can_be_overridden() -> None:
    settings = Settings(
        otel_enabled=True,
        otel_service_name="scraper-layer-prod",
        otel_exporter_otlp_endpoint="http://otel-collector:4317",
    )

    assert settings.otel_enabled is True
    assert settings.otel_service_name == "scraper-layer-prod"
    assert settings.otel_exporter_otlp_endpoint == "http://otel-collector:4317"


def test_proxy_sessions_are_disabled_by_default() -> None:
    assert Settings().proxy_session_integration_enabled is False


def test_access_challenge_stream_requires_positive_maxlen() -> None:
    assert Settings().redis_access_challenge_maxlen == 10_000
    with pytest.raises(ValueError):
        Settings(redis_access_challenge_maxlen=0)


def test_empty_tool_proxy_urls_are_normalized_to_none() -> None:
    settings = Settings(tool_http_proxy_url="", tool_socks_proxy_url="   ")

    assert settings.tool_http_proxy_url is None
    assert settings.tool_socks_proxy_url is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("tool_http_proxy_url", "socks5://proxy:1080"),
        ("tool_socks_proxy_url", "http://proxy:8080"),
        ("tool_http_proxy_url", "not-a-url"),
        ("tool_http_proxy_url", "http://proxy"),
        ("tool_http_proxy_url", "http://proxy:not-a-port"),
        ("tool_socks_proxy_url", "socks5://proxy"),
    ],
)
def test_tool_proxy_urls_reject_wrong_schemes(field: str, value: str) -> None:
    with pytest.raises(ValueError):
        Settings(**{field: value})


def test_additional_proxy_allow_list_is_validated_and_normalized() -> None:
    settings = Settings(
        tool_additional_allowed_proxy_urls=(
            " http://campaign-proxy:8080 ;socks5://socks-proxy:1080 "
        )
    )

    assert settings.tool_additional_allowed_proxy_urls == (
        "http://campaign-proxy:8080;socks5://socks-proxy:1080"
    )

    with pytest.raises(ValueError):
        Settings(tool_additional_allowed_proxy_urls="file:///tmp/not-a-proxy")


def test_approval_signing_key_is_optional_but_cannot_be_weak() -> None:
    assert Settings(approval_signing_key="").approval_signing_key is None

    with pytest.raises(ValueError, match="at least 32 bytes"):
        Settings(approval_signing_key="too-short")

    key = "a-secure-test-key-with-at-least-32-bytes"
    assert Settings(approval_signing_key=key).approval_signing_key == key
