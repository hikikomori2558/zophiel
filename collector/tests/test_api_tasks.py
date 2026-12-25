from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

import scraper_orchestration.api.app as app_module
from scraper_orchestration.config import Settings
from scraper_orchestration.core.contracts import (
    AccessChallenge,
    ApprovalBinding,
    ApprovalLease,
    ApprovalLeaseState,
    ApprovalRequestState,
    ScrapeTask,
)


UTC = timezone.utc
APPROVAL_KEY = "test-approval-signing-key-with-more-than-32-bytes"
APPROVER_TOKEN = "test-approver-token"
DENIER_TOKEN = "test-denier-token"


class FakeBroker:
    instances: list["FakeBroker"] = []

    def __init__(self, **_kwargs) -> None:
        self.enqueued_task = None
        self.audit_events = []
        self.access_challenges = {}
        self.approval_requests = {}
        self.approval_leases = {}
        self.__class__.instances.append(self)

    async def connect(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def stream_length(self, _stream: str) -> int:
        return 0

    @staticmethod
    def parser_task_stream(base_stream: str, parser_type: str) -> str:
        return f"{base_stream}:{parser_type}"

    async def frontier_length(self) -> int:
        return 0

    async def scope_backlog_count(self, _scope: str | None) -> int:
        return 0

    async def enqueue_frontier_task(self, task, **_kwargs) -> str:
        self.enqueued_task = task
        return "frontier-id"

    async def enqueue_task(self, task, **_kwargs) -> str:
        self.enqueued_task = task
        return "stream-id"

    async def publish_audit_event(self, event) -> str:
        self.audit_events.append(event)
        return "audit-id"

    async def get_access_challenge(self, message_id):
        return self.access_challenges.get(message_id)

    async def store_approval_request(self, request) -> bool:
        if request.request_id in self.approval_requests:
            return False
        self.approval_requests[request.request_id] = request
        return True

    async def get_approval_request(self, request_id):
        return self.approval_requests.get(request_id)

    async def activate_approval_request(self, *, pending, approved, lease) -> bool:
        current = self.approval_requests.get(pending.request_id)
        if current is None or current.state != ApprovalRequestState.PENDING:
            return False
        self.approval_requests[pending.request_id] = approved
        self.approval_leases[lease.approval_id] = lease
        return True

    async def get_approval_lease(self, approval_id):
        return self.approval_leases.get(approval_id)

    async def deny_approval_request(self, *, pending, denied) -> bool:
        current = self.approval_requests.get(pending.request_id)
        if current is None or current.state != ApprovalRequestState.PENDING:
            return False
        self.approval_requests[pending.request_id] = denied
        return True

    async def resume_access_challenge_with_approval(
        self,
        *,
        message_id,
        lease,
        reset_attempt=True,
    ):
        challenge = self.access_challenges.pop(message_id, None)
        if challenge is None:
            return None
        task = challenge.task.model_copy(update={"attempt": 1 if reset_attempt else challenge.task.attempt})
        task = task.model_copy(
            update={
                "approval": ApprovalBinding(
                    approval_id=lease.approval_id,
                    capability=lease.capability,
                    task_digest=lease.task_digest,
                    expires_at=lease.expires_at,
                )
            }
        )
        self.enqueued_task = task
        self.approval_leases[lease.approval_id] = ApprovalLease.model_validate(
            {
                **lease.model_dump(mode="python"),
                "state": ApprovalLeaseState.BOUND,
                "bound_stream_message_id": "resumed-id",
            }
        )
        return "resumed-id"

    async def revoke_approval_lease(self, *, approval_id, actor, reason) -> bool:
        lease = self.approval_leases.get(approval_id)
        if lease is None:
            return False
        self.approval_leases[approval_id] = ApprovalLease.model_validate(
            {
                **lease.model_dump(mode="python"),
                "state": ApprovalLeaseState.REVOKED,
                "revoked_at": datetime.now(UTC),
                "revoked_by": actor,
                "revoke_reason": reason,
            }
        )
        return True


def _client(monkeypatch, settings: Settings) -> tuple[TestClient, FakeBroker]:
    FakeBroker.instances.clear()
    monkeypatch.setattr(app_module, "RedisStreamsBroker", FakeBroker)
    settings = settings.model_copy(update={"api_token": "test-api-token"})
    client = TestClient(
        app_module.create_app(settings),
        headers={"Authorization": "Bearer test-api-token"},
    )
    return client, FakeBroker.instances[-1]


def _park_challenge(broker: FakeBroker, message_id: str = "100-0") -> AccessChallenge:
    challenge = AccessChallenge(
        task=ScrapeTask(
            target_url="https://example.com/protected",
            parser_type="company_profile",
            payload={"query": "one"},
            attempt=2,
        ),
        reason="captcha required",
        challenge_type="captcha",
        expires_at=datetime.now(UTC) + timedelta(minutes=15),
    )
    broker.access_challenges[message_id] = challenge
    return challenge


def test_api_fails_closed_when_auth_is_not_configured(monkeypatch) -> None:
    FakeBroker.instances.clear()
    monkeypatch.setattr(app_module, "RedisStreamsBroker", FakeBroker)
    client = TestClient(app_module.create_app(Settings(api_token=None, api_tokens=None)))
    broker = FakeBroker.instances[-1]

    with client:
        response = client.post(
            "/tasks",
            json={"target_url": "https://example.com", "parser_type": "company_profile"},
        )
        health = client.get("/healthz")
        metrics = client.get("/metrics")
        openapi = client.get("/openapi.json")

    assert response.status_code == 503
    assert response.json()["detail"] == "api_auth_not_configured"
    assert broker.enqueued_task is None
    assert health.status_code == 200
    assert metrics.status_code == 200
    assert openapi.status_code == 404


def test_api_rejects_missing_invalid_and_insufficient_tokens(monkeypatch) -> None:
    FakeBroker.instances.clear()
    monkeypatch.setattr(app_module, "RedisStreamsBroker", FakeBroker)
    settings = Settings(api_tokens="read-token:streams:read")
    client = TestClient(app_module.create_app(settings))
    payload = {"target_url": "https://example.com", "parser_type": "company_profile"}

    with client:
        missing = client.post("/tasks", json=payload)
        invalid = client.post(
            "/tasks",
            json=payload,
            headers={"Authorization": "Bearer invalid-token"},
        )
        insufficient = client.post(
            "/tasks",
            json=payload,
            headers={"Authorization": "Bearer read-token"},
        )

    assert missing.status_code == 401
    assert missing.headers["www-authenticate"] == "Bearer"
    assert invalid.status_code == 401
    assert insufficient.status_code == 403
    assert FakeBroker.instances[-1].enqueued_task is None


def test_api_rejects_unknown_parser_type(monkeypatch) -> None:
    client, broker = _client(monkeypatch, Settings())

    with client:
        response = client.post(
            "/tasks",
            json={"target_url": "https://example.com", "parser_type": "not_registered"},
        )

    assert response.status_code == 422
    assert response.json()["detail"] == "unknown_parser_type"
    assert broker.enqueued_task is None
    assert broker.audit_events[-1].reason == "unknown_parser_type"


def test_api_rejects_sticky_mode_while_integration_is_disabled(monkeypatch) -> None:
    client, broker = _client(monkeypatch, Settings())

    with client:
        response = client.post(
            "/tasks",
            json={
                "target_url": "https://example.com",
                "parser_type": "company_profile",
                "proxy_mode": "sticky",
            },
        )

    assert response.status_code == 422
    assert response.json()["detail"] == "sticky_proxy_sessions_disabled"
    assert broker.enqueued_task is None


def test_api_denies_unlisted_active_scan_target(monkeypatch) -> None:
    monkeypatch.setitem(app_module.PARSER_REGISTRY, "nuclei_scan", object())
    client, broker = _client(monkeypatch, Settings())

    with client:
        response = client.post(
            "/tasks",
            json={"target_url": "https://example.com", "parser_type": "nuclei_scan"},
        )

    assert response.status_code == 403
    assert response.json()["detail"] == "active_scan_target_not_authorized"
    assert broker.enqueued_task is None


def test_api_adds_reviewed_proxy_default_to_authorized_tool(monkeypatch) -> None:
    monkeypatch.setitem(app_module.PARSER_REGISTRY, "nuclei_scan", object())
    settings = Settings(
        active_scan_allowed_domains="example.com",
        tool_http_proxy_url="http://proxy-core:8080",
    )
    client, broker = _client(monkeypatch, settings)

    with client:
        response = client.post(
            "/tasks",
            json={"target_url": "https://example.com", "parser_type": "nuclei_scan"},
        )

    assert response.status_code == 202
    assert broker.enqueued_task.payload["proxy_url"] == "http://proxy-core:8080"


def test_api_rejects_authorized_proxy_required_task_without_proxy(monkeypatch) -> None:
    monkeypatch.setitem(app_module.PARSER_REGISTRY, "nuclei_scan", object())
    settings = Settings(active_scan_allowed_domains="example.com")
    client, broker = _client(monkeypatch, settings)

    with client:
        response = client.post(
            "/tasks",
            json={"target_url": "https://example.com", "parser_type": "nuclei_scan"},
        )

    assert response.status_code == 422
    assert response.json()["detail"] == "required_proxy_not_configured"
    assert broker.enqueued_task is None


def test_api_rejects_unapproved_task_proxy_endpoint(monkeypatch) -> None:
    task_proxy = "http://unapproved-proxy:8080"
    settings = Settings(tool_http_proxy_url="http://default-proxy:8080")
    client, broker = _client(monkeypatch, settings)

    with client:
        response = client.post(
            "/tasks",
            json={
                "target_url": "https://example.com",
                "parser_type": "sherlock_lookup",
                "payload": {"username": "alice", "proxy_url": task_proxy},
            },
        )

    assert response.status_code == 422
    assert response.json()["detail"] == "proxy_endpoint_not_approved"
    assert broker.enqueued_task is None


def test_api_rejects_source_only_regional_profile_before_queue(monkeypatch) -> None:
    client, broker = _client(monkeypatch, Settings())

    with client:
        response = client.post(
            "/tasks",
            json={
                "target_url": "https://datalex.am/",
                "parser_type": "regional_source",
                "payload": {"source_id": "am_datalex_judiciary", "query": {}},
            },
        )

    assert response.status_code == 422
    assert response.json()["detail"] == "regional_source_profile_rejected"
    assert broker.enqueued_task is None


def test_api_accepts_exact_active_regional_profile(monkeypatch) -> None:
    client, broker = _client(monkeypatch, Settings(scheduler_enabled=False))

    with client:
        response = client.post(
            "/tasks",
            json={
                "target_url": "https://data.gov.ua/api/3/action/package_show",
                "parser_type": "regional_source",
                "payload": {
                    "source_id": "ua_data_gov_dataset_metadata",
                    "query": {"dataset_id": "example-dataset"},
                },
            },
        )

    assert response.status_code == 202
    assert broker.enqueued_task.payload["source_id"] == "ua_data_gov_dataset_metadata"


def test_api_lists_regional_source_states(monkeypatch) -> None:
    client, _ = _client(monkeypatch, Settings())

    with client:
        response = client.get("/regional-sources?country_code=UA")

    assert response.status_code == 200
    source_ids = {entry["source_id"] for entry in response.json()}
    assert "ua_nazk_declarations" in source_ids
    assert "ua_court_open_dumps" in source_ids


def test_api_approval_request_lease_and_resume_flow(monkeypatch) -> None:
    client, broker = _client(
        monkeypatch,
        Settings(
            approval_signing_key=APPROVAL_KEY,
            api_tokens=f"{APPROVER_TOKEN}:approvals:approve",
        ),
    )
    challenge = _park_challenge(broker)

    with client:
        requested = client.post(
            "/access-challenges/100-0/approval-requests",
            json={
                "purpose": "Возобновить одну проверенную оператором задачу",
                "lease_ttl_seconds": 300,
            },
        )
        assert requested.status_code == 201
        request_id = requested.json()["request_id"]

        fetched_request = client.get(f"/approval-requests/{request_id}")
        assert fetched_request.status_code == 200
        assert fetched_request.json()["state"] == "pending"

        approved = client.post(
            f"/approval-requests/{request_id}/approve",
            json={"approved": True},
            headers={"Authorization": f"Bearer {APPROVER_TOKEN}"},
        )
        assert approved.status_code == 200
        lease = approved.json()
        assert lease["state"] == "active"
        assert lease["max_uses"] == 1
        assert lease["task_id"] == challenge.task.task_id
        assert lease["signature"] != "0" * 64

        resumed = client.post(
            "/access-challenges/100-0/resume",
            json={"approval_id": lease["approval_id"]},
        )

    assert resumed.status_code == 200
    assert resumed.json() == {
        "source_stream_message_id": "100-0",
        "new_stream_message_id": "resumed-id",
    }
    assert broker.enqueued_task.attempt == 1
    assert broker.enqueued_task.approval.approval_id == lease["approval_id"]
    assert broker.enqueued_task.approval.task_digest == lease["task_digest"]
    assert broker.approval_leases[lease["approval_id"]].state == ApprovalLeaseState.BOUND
    assert [event.action for event in broker.audit_events] == [
        "approval.request",
        "approval.grant",
        "access_challenge.resume",
    ]


def test_api_challenge_resume_rejects_legacy_boolean(monkeypatch) -> None:
    client, broker = _client(
        monkeypatch,
        Settings(
            approval_signing_key=APPROVAL_KEY,
            api_tokens=f"{APPROVER_TOKEN}:approvals:approve",
        ),
    )
    _park_challenge(broker)

    with client:
        response = client.post(
            "/access-challenges/100-0/resume",
            json={"authorized_session_confirmed": True},
        )

    assert response.status_code == 422
    assert broker.enqueued_task is None


def test_approval_inputs_reject_undeclared_secret_fields(monkeypatch) -> None:
    client, broker = _client(monkeypatch, Settings(approval_signing_key=APPROVAL_KEY))
    _park_challenge(broker)

    with client:
        response = client.post(
            "/access-challenges/100-0/approval-requests",
            json={
                "purpose": "Запросить одно точное возобновление задачи",
                "cookie": "raw-secret-must-not-be-accepted",
            },
        )

    assert response.status_code == 422
    assert broker.approval_requests == {}


def test_api_approval_is_fail_closed_without_signing_key(monkeypatch) -> None:
    client, broker = _client(monkeypatch, Settings(approval_signing_key=None))
    _park_challenge(broker)

    with client:
        response = client.post(
            "/access-challenges/100-0/approval-requests",
            json={"purpose": "Запросить одно точное возобновление задачи"},
        )

    assert response.status_code == 503
    assert response.json()["detail"] == "approval_signing_not_configured"
    assert broker.approval_requests == {}


def test_api_revoked_approval_cannot_resume_challenge(monkeypatch) -> None:
    client, broker = _client(
        monkeypatch,
        Settings(
            approval_signing_key=APPROVAL_KEY,
            api_tokens=f"{APPROVER_TOKEN}:approvals:approve",
        ),
    )
    _park_challenge(broker)

    with client:
        requested = client.post(
            "/access-challenges/100-0/approval-requests",
            json={"purpose": "Проверить отзыв разрешения до запуска"},
        )
        request_id = requested.json()["request_id"]
        approved = client.post(
            f"/approval-requests/{request_id}/approve",
            json={"approved": True},
            headers={"Authorization": f"Bearer {APPROVER_TOKEN}"},
        )
        approval_id = approved.json()["approval_id"]
        revoked = client.post(
            f"/approval-leases/{approval_id}/revoke",
            json={"reason": "Оператор отменил разрешение до запуска"},
        )
        resumed = client.post(
            "/access-challenges/100-0/resume",
            json={"approval_id": approval_id},
        )

    assert revoked.status_code == 204
    assert resumed.status_code == 409
    assert broker.enqueued_task is None
    assert broker.approval_leases[approval_id].state == ApprovalLeaseState.REVOKED


def test_api_forbids_requester_from_approving_own_request(monkeypatch) -> None:
    client, broker = _client(
        monkeypatch,
        Settings(approval_signing_key=APPROVAL_KEY),
    )
    _park_challenge(broker)

    with client:
        requested = client.post(
            "/access-challenges/100-0/approval-requests",
            json={"purpose": "Проверить технический запрет self approval"},
        )
        response = client.post(
            f"/approval-requests/{requested.json()['request_id']}/approve",
            json={"approved": True},
        )

    assert response.status_code == 403
    assert response.json()["detail"] == "approval_self_approval_forbidden"
    assert broker.approval_leases == {}
    assert broker.audit_events[-1].outcome == "rejected"


def test_api_operator_can_explicitly_deny_pending_request(monkeypatch) -> None:
    client, broker = _client(
        monkeypatch,
        Settings(
            approval_signing_key=APPROVAL_KEY,
            api_tokens=(
                f"{DENIER_TOKEN}:approvals:deny;"
                f"{APPROVER_TOKEN}:approvals:approve"
            ),
        ),
    )
    _park_challenge(broker)

    with client:
        requested = client.post(
            "/access-challenges/100-0/approval-requests",
            json={"purpose": "Получить явное решение оператора"},
        )
        request_id = requested.json()["request_id"]
        denied = client.post(
            f"/approval-requests/{request_id}/deny",
            json={"reason": "Оператор отклонил повторный запуск"},
            headers={"Authorization": f"Bearer {DENIER_TOKEN}"},
        )
        approve_after_denial = client.post(
            f"/approval-requests/{request_id}/approve",
            json={"approved": True},
            headers={"Authorization": f"Bearer {APPROVER_TOKEN}"},
        )

    assert denied.status_code == 200
    assert denied.json()["state"] == "denied"
    assert denied.json()["denial_reason"] == (
        "Оператор отклонил повторный запуск"
    )
    assert approve_after_denial.status_code == 409
    assert broker.approval_leases == {}
    assert broker.audit_events[-1].action == "approval.deny"
