from __future__ import annotations

from dataclasses import dataclass

from scraper_orchestration.core.contracts import ScrapeTask
from scraper_orchestration.resilience.target_authorization import TargetAuthorizer


@dataclass(frozen=True)
class AdmissionDecision:
    allowed: bool
    reason: str | None = None
    retry_after_seconds: int | None = None
    status_code: int | None = None


@dataclass(frozen=True)
class AdmissionSnapshot:
    task_stream_length: int
    domain_pending_count: int


class AdmissionController:
    def __init__(
        self,
        *,
        enabled: bool,
        max_task_stream_length: int,
        max_tasks_per_domain: int,
        target_authorizer: TargetAuthorizer | None = None,
    ) -> None:
        self.enabled = enabled
        self.max_task_stream_length = max_task_stream_length
        self.max_tasks_per_domain = max_tasks_per_domain
        self.target_authorizer = target_authorizer or TargetAuthorizer()

    def authorize(self, task: ScrapeTask) -> AdmissionDecision:
        decision = self.target_authorizer.authorize(task)
        if decision.allowed:
            return AdmissionDecision(True)
        return AdmissionDecision(
            False,
            reason=decision.reason,
            status_code=403,
        )

    def decide(self, *, task: ScrapeTask, snapshot: AdmissionSnapshot) -> AdmissionDecision:
        authorization = self.authorize(task)
        if not authorization.allowed:
            return authorization
        if not self.enabled:
            return AdmissionDecision(True)
        if snapshot.task_stream_length >= self.max_task_stream_length:
            return AdmissionDecision(
                False,
                reason="task_stream_backpressure",
                retry_after_seconds=30,
                status_code=429,
            )
        if task.domain and snapshot.domain_pending_count >= self.max_tasks_per_domain:
            return AdmissionDecision(
                False,
                reason="domain_backpressure",
                retry_after_seconds=60,
                status_code=429,
            )
        return AdmissionDecision(True)
