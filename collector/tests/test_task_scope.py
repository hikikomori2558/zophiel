from __future__ import annotations

import re

import pytest

from scraper_orchestration.core.contracts import ScrapeTask
from scraper_orchestration.core.task_scope import (
    TaskScopeError,
    task_guard_scope,
    task_guard_target,
    target_scope_token,
)


def test_payload_target_drives_guard_instead_of_legacy_url_or_domain() -> None:
    task = ScrapeTask(
        target_url="https://queue-label.invalid/path",
        parser_type="bbot_scan",
        domain="forged.invalid",
        payload={"target": "Api.Example.COM."},
    )

    assert task_guard_target(task) == "Api.Example.COM."
    assert task_guard_scope(task) == target_scope_token("api.example.com")
    assert task_guard_scope(task) != target_scope_token("queue-label.invalid")


def test_url_target_parsers_use_target_url() -> None:
    task = ScrapeTask(
        target_url="https://Api.Example.com:8443/path",
        parser_type="nuclei_scan",
        payload={"target": "ignored.example.net"},
    )

    assert task_guard_scope(task) == target_scope_token("api.example.com")


def test_cidr_scope_is_canonical_and_single_host_network_matches_ip() -> None:
    assert target_scope_token("192.0.2.7/24") == target_scope_token("192.0.2.0/24")
    assert target_scope_token("192.0.2.7/32") == target_scope_token("192.0.2.7")


def test_zgrab_scope_uses_discovered_service_host_and_ignores_port() -> None:
    first = ScrapeTask(
        target_url="https://queue-label.invalid",
        parser_type="zgrab2_grab",
        payload={
            "source_scan_task_id": "source-1",
            "service": {"host": "2001:db8::42", "port": 443, "protocol": "tls"},
        },
    )
    second = first.model_copy(
        update={
            "payload": {
                "source_scan_task_id": "source-2",
                "service": {"host": "2001:0db8::42", "port": 8443, "protocol": "tls"},
            }
        }
    )

    assert task_guard_scope(first) == task_guard_scope(second)


def test_multi_target_payload_is_rejected() -> None:
    task = ScrapeTask(
        target_url="https://queue-label.invalid",
        parser_type="nettacker_scan",
        payload={"target": "example.com,example.net"},
    )

    with pytest.raises(TaskScopeError, match="separate tasks"):
        task_guard_scope(task)


@pytest.mark.parametrize(
    "parser_type",
    ["sherlock_lookup", "maigret_lookup", "ivre_query"],
)
def test_passive_fanout_and_query_parsers_have_no_target_guard(parser_type: str) -> None:
    task = ScrapeTask(target_url="https://queue-label.invalid", parser_type=parser_type)

    assert task_guard_scope(task) is None


def test_scope_token_is_fixed_length_and_does_not_expose_target() -> None:
    token = target_scope_token("Sensitive.Example.com")

    assert re.fullmatch(r"v1-[0-9a-f]{64}", token)
    assert "example" not in token


def test_unreviewed_active_parser_has_no_fallback_scope() -> None:
    task = ScrapeTask(target_url="https://example.com", parser_type="future_parser")

    with pytest.raises(TaskScopeError, match="no reviewed target mapping"):
        task_guard_scope(task)
