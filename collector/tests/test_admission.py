from __future__ import annotations

from scraper_orchestration.resilience.admission import (
    AdmissionController,
    AdmissionSnapshot,
)
from scraper_orchestration.core.contracts import ScrapeTask
from scraper_orchestration.resilience.target_authorization import TargetAuthorizer


def test_admission_rejects_when_task_stream_is_full() -> None:
    controller = AdmissionController(
        enabled=True,
        max_task_stream_length=10,
        max_tasks_per_domain=100,
    )
    task = ScrapeTask(target_url="https://example.com", parser_type="company_profile")

    decision = controller.decide(
        task=task,
        snapshot=AdmissionSnapshot(task_stream_length=10, domain_pending_count=0),
    )

    assert decision.allowed is False
    assert decision.reason == "task_stream_backpressure"


def test_admission_rejects_when_domain_is_full() -> None:
    controller = AdmissionController(
        enabled=True,
        max_task_stream_length=100,
        max_tasks_per_domain=10,
    )
    task = ScrapeTask(target_url="https://example.com", parser_type="company_profile")

    decision = controller.decide(
        task=task,
        snapshot=AdmissionSnapshot(task_stream_length=0, domain_pending_count=10),
    )

    assert decision.allowed is False
    assert decision.reason == "domain_backpressure"


def test_target_authorization_is_not_bypassed_when_backpressure_is_disabled() -> None:
    controller = AdmissionController(
        enabled=False,
        max_task_stream_length=100,
        max_tasks_per_domain=100,
    )
    task = ScrapeTask(target_url="https://example.com", parser_type="nuclei_scan")

    decision = controller.decide(
        task=task,
        snapshot=AdmissionSnapshot(task_stream_length=0, domain_pending_count=0),
    )

    assert decision.allowed is False
    assert decision.reason == "active_scan_target_not_authorized"
    assert decision.status_code == 403


def test_admission_allows_authorized_active_target() -> None:
    controller = AdmissionController(
        enabled=True,
        max_task_stream_length=100,
        max_tasks_per_domain=100,
        target_authorizer=TargetAuthorizer(allowed_domains="example.com"),
    )
    task = ScrapeTask(target_url="https://api.example.com", parser_type="nuclei_scan")

    decision = controller.decide(
        task=task,
        snapshot=AdmissionSnapshot(task_stream_length=0, domain_pending_count=0),
    )

    assert decision.allowed is True
