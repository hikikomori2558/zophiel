from __future__ import annotations

from scraper_orchestration.core.contracts import ScrapeTask
from scraper_orchestration.core.tool_policy import (
    enrich_task_with_default_proxy,
    parser_requires_target_authorization,
    task_proxy_validation_error,
)


def test_reviewed_http_tool_receives_http_default() -> None:
    task = ScrapeTask(target_url="https://example.com", parser_type="sherlock_lookup")

    enriched = enrich_task_with_default_proxy(
        task,
        http_proxy_url="http://http-proxy:8080",
        socks_proxy_url="socks5://socks-proxy:1080",
    )

    assert enriched.payload["proxy_url"] == "http://http-proxy:8080"
    assert task.payload == {}


def test_task_proxy_is_never_overwritten() -> None:
    task = ScrapeTask(
        target_url="https://example.com",
        parser_type="nuclei_scan",
        payload={"proxy_url": "http://tenant-proxy:3128"},
    )

    enriched = enrich_task_with_default_proxy(
        task,
        http_proxy_url="http://default-proxy:8080",
        socks_proxy_url="socks5://socks-proxy:1080",
    )

    assert enriched is task
    assert enriched.payload["proxy_url"] == "http://tenant-proxy:3128"


def test_null_task_proxy_does_not_suppress_reviewed_default() -> None:
    task = ScrapeTask(
        target_url="https://example.com",
        parser_type="nuclei_scan",
        payload={"proxy_url": None},
    )

    enriched = enrich_task_with_default_proxy(
        task,
        http_proxy_url="http://default-proxy:8080",
        socks_proxy_url=None,
    )

    assert enriched.payload["proxy_url"] == "http://default-proxy:8080"


def test_reviewed_socks_tool_receives_socks_default() -> None:
    task = ScrapeTask(target_url="https://example.com", parser_type="nettacker_scan")

    enriched = enrich_task_with_default_proxy(
        task,
        http_proxy_url="http://http-proxy:8080",
        socks_proxy_url="socks5://socks-proxy:1080",
    )

    assert enriched.payload["proxy_url"] == "socks5://socks-proxy:1080"


def test_zgrab2_never_receives_implicit_proxy() -> None:
    task = ScrapeTask(target_url="https://example.com", parser_type="zgrab2_grab")

    enriched = enrich_task_with_default_proxy(
        task,
        http_proxy_url="http://http-proxy:8080",
        socks_proxy_url="socks5://socks-proxy:1080",
    )

    assert enriched is task
    assert "proxy_url" not in enriched.payload


def test_raw_tool_never_receives_implicit_proxy() -> None:
    task = ScrapeTask(target_url="http://192.0.2.1", parser_type="masscan_scan")

    enriched = enrich_task_with_default_proxy(
        task,
        http_proxy_url="http://default-proxy:8080",
        socks_proxy_url="socks5://socks-proxy:1080",
    )

    assert enriched is task
    assert "proxy_url" not in enriched.payload


def test_unknown_parser_defaults_to_active_scan_policy() -> None:
    assert parser_requires_target_authorization("future_parser") is True


def test_required_proxy_policy_fails_closed_without_operator_default() -> None:
    task = ScrapeTask(target_url="https://example.com", parser_type="sherlock_lookup")

    error = task_proxy_validation_error(
        task,
        http_proxy_url=None,
        socks_proxy_url=None,
    )

    assert error == "required_proxy_not_configured"


def test_task_proxy_must_be_in_operator_allow_list() -> None:
    task = ScrapeTask(
        target_url="https://example.com",
        parser_type="sherlock_lookup",
        payload={"proxy_url": "http://campaign-proxy:8080"},
    )

    denied = task_proxy_validation_error(
        task,
        http_proxy_url="http://default-proxy:8080",
        socks_proxy_url=None,
    )
    allowed = task_proxy_validation_error(
        task,
        http_proxy_url="http://default-proxy:8080",
        socks_proxy_url=None,
        additional_proxy_urls="http://campaign-proxy:8080",
    )

    assert denied == "proxy_endpoint_not_approved"
    assert allowed is None
