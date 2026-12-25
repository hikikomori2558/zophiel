from __future__ import annotations

import pytest

from scraper_orchestration.core.contracts import ScrapeTask
from scraper_orchestration.resilience.target_authorization import TargetAuthorizer


def test_passive_parser_does_not_require_allow_list() -> None:
    task = ScrapeTask(target_url="https://example.com", parser_type="sherlock_lookup")

    assert TargetAuthorizer().authorize(task).allowed is True


def test_unknown_parser_is_conservatively_treated_as_active() -> None:
    task = ScrapeTask(target_url="https://example.com", parser_type="new_tool")

    decision = TargetAuthorizer().authorize(task)

    assert decision.allowed is False
    assert decision.reason == "active_scan_target_invalid"


def test_domain_allow_list_authorizes_exact_domain_and_subdomains() -> None:
    authorizer = TargetAuthorizer(allowed_domains="example.com")

    exact = ScrapeTask(target_url="https://example.com", parser_type="nuclei_scan")
    subdomain = ScrapeTask(target_url="https://api.dev.example.com", parser_type="nuclei_scan")

    assert authorizer.authorize(exact).allowed is True
    assert authorizer.authorize(subdomain).allowed is True


def test_domain_allow_list_rejects_suffix_lookalike() -> None:
    authorizer = TargetAuthorizer(allowed_domains="example.com")
    task = ScrapeTask(target_url="https://notexample.com", parser_type="nuclei_scan")

    assert authorizer.authorize(task).allowed is False


def test_cidr_allow_list_requires_complete_target_containment() -> None:
    authorizer = TargetAuthorizer(allowed_cidrs="192.0.2.0/24")
    allowed = ScrapeTask(
        target_url="http://192.0.2.10",
        parser_type="masscan_scan",
        payload={"cidr": "192.0.2.0/25"},
    )
    too_broad = ScrapeTask(
        target_url="http://192.0.2.10",
        parser_type="masscan_scan",
        payload={"cidr": "192.0.2.0/23"},
    )

    assert authorizer.authorize(allowed).allowed is True
    assert authorizer.authorize(too_broad).allowed is False


def test_ipv6_address_is_authorized_by_ipv6_network() -> None:
    authorizer = TargetAuthorizer(allowed_cidrs="2001:db8::/32")
    task = ScrapeTask(
        target_url="https://queue-label.invalid",
        parser_type="zgrab2_grab",
        payload={
            "source_scan_task_id": "source-task",
            "service": {"host": "2001:db8::42", "port": 443, "protocol": "tls"},
        },
    )

    assert authorizer.authorize(task).allowed is True


def test_payload_target_is_authorized_instead_of_technical_target_url() -> None:
    authorizer = TargetAuthorizer(allowed_domains="example.com")
    task = ScrapeTask(
        target_url="https://queue-label.invalid",
        parser_type="bbot_scan",
        payload={"target": "api.example.com"},
    )

    assert authorizer.authorize(task).allowed is True


def test_multiple_payload_targets_fail_closed() -> None:
    authorizer = TargetAuthorizer(allowed_domains="example.com,example.net")
    task = ScrapeTask(
        target_url="https://queue-label.invalid",
        parser_type="nettacker_scan",
        payload={"target": "example.com,example.net"},
    )

    decision = authorizer.authorize(task)

    assert decision.allowed is False
    assert decision.reason == "active_scan_target_invalid"


def test_invalid_cidr_configuration_fails_closed() -> None:
    with pytest.raises(ValueError, match="Invalid active-scan CIDR"):
        TargetAuthorizer(allowed_cidrs="not-a-cidr")
