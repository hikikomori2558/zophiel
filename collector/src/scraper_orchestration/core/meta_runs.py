from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal
try:
    from enum import StrEnum
except ImportError:  # Python < 3.11; оставляю для удобства локальной разработки
    from enum import Enum

    class StrEnum(str, Enum):  # type: ignore[no-redef]
        pass

try:
    from typing import Self
except ImportError:  # Python < 3.11; оставляю для удобства локальной разработки
    from typing import TypeVar

    Self = TypeVar("Self")  # type: ignore[misc,assignment]
from typing import Any, Literal, Mapping
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


UTC = timezone.utc

_SAFE_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,159}$")
_SAFE_PROVIDER_HANDLE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,511}$")
_SHA256 = re.compile(r"^[a-f0-9]{64}$")
_IDEMPOTENCY_KEY = re.compile(r"^meta-run:v1:[a-f0-9]{64}$")
_UNSET = object()


def _as_utc(value: datetime, *, field_name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")
    return value.astimezone(UTC)


class MetaRunProvider(StrEnum):
    AXIOM = "axiom"
    RECONFTW = "reconftw"


class MetaRunPhase(StrEnum):
    SUBMITTING = "SUBMITTING"
    RUNNING = "RUNNING"
    COLLECTING = "COLLECTING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"


TERMINAL_META_RUN_PHASES = frozenset(
    {
        MetaRunPhase.SUCCEEDED,
        MetaRunPhase.FAILED,
        MetaRunPhase.CANCELLED,
        MetaRunPhase.EXPIRED,
    }
)

_ALLOWED_TRANSITIONS: dict[MetaRunPhase, frozenset[MetaRunPhase]] = {
    MetaRunPhase.SUBMITTING: frozenset(
        {
            MetaRunPhase.SUBMITTING,
            MetaRunPhase.RUNNING,
            MetaRunPhase.FAILED,
            MetaRunPhase.CANCELLED,
            MetaRunPhase.EXPIRED,
        }
    ),
    MetaRunPhase.RUNNING: frozenset(
        {
            MetaRunPhase.RUNNING,
            MetaRunPhase.COLLECTING,
            MetaRunPhase.FAILED,
            MetaRunPhase.CANCELLED,
            MetaRunPhase.EXPIRED,
        }
    ),
    MetaRunPhase.COLLECTING: frozenset(
        {
            MetaRunPhase.COLLECTING,
            MetaRunPhase.SUCCEEDED,
            MetaRunPhase.FAILED,
            MetaRunPhase.CANCELLED,
            MetaRunPhase.EXPIRED,
        }
    ),
    MetaRunPhase.SUCCEEDED: frozenset(),
    MetaRunPhase.FAILED: frozenset(),
    MetaRunPhase.CANCELLED: frozenset(),
    MetaRunPhase.EXPIRED: frozenset(),
}


class InvalidMetaRunTransition(ValueError):
    """Предложенное состояние meta-run не следует из текущего состояния."""


class MetaRunBudget(BaseModel):
    """Жёсткие операторские лимиты удалённого или долгого запуска инструмента."""

    max_runtime_seconds: int = Field(ge=60, le=7 * 24 * 60 * 60)
    max_instances: int = Field(default=1, ge=1, le=10_000)
    max_cost_usd: Decimal | None = Field(default=None, ge=Decimal("0"))

    model_config = ConfigDict(extra="forbid", frozen=True)


def fingerprint_meta_run_request(request: Mapping[str, Any]) -> str:
    """Возвращаю стабильный digest, не сохраняя содержимое запроса.

    Caller должен передать проверенное намерение исполнения без секретов. В
    :class:`MetaRunState` сохраняется только итоговый digest, а не сам запрос.
    """

    encoded = json.dumps(
        request,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def deterministic_meta_run_idempotency_key(
    *,
    provider: MetaRunProvider | str,
    tenant_id: str,
    task_id: str,
    target_scope: str,
    request_fingerprint: str,
) -> str:
    """Строю стабильный ключ сверки удалённого submit после сбоя."""

    provider_value = MetaRunProvider(provider).value
    material = json.dumps(
        {
            "provider": provider_value,
            "request_fingerprint": request_fingerprint.lower(),
            "target_scope": target_scope,
            "task_id": task_id,
            "tenant_id": tenant_id,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return f"meta-run:v1:{hashlib.sha256(material).hexdigest()}"


class MetaRunState(BaseModel):
    """Сохранённое состояние одного запуска orchestration Axiom или reconFTW.

    Я намеренно не допускаю произвольные payload, environment, command или
    metadata. Credentials разрешаются отдельно для каждой короткой фазы и
    никогда не сериализуются в это состояние.
    """

    schema_version: Literal[1] = 1
    run_id: str
    task_id: str
    tenant_id: str
    project_id: str | None = None
    campaign_id: str | None = None
    provider: MetaRunProvider
    target_scope: str
    request_fingerprint: str
    idempotency_key: str
    phase: MetaRunPhase = MetaRunPhase.SUBMITTING
    state_version: int = Field(default=1, ge=1)
    budget: MetaRunBudget
    consumed_cost_usd: Decimal = Field(default=Decimal("0"), ge=Decimal("0"))
    provider_handle: str | None = None
    next_poll_at: datetime | None = None
    poll_count: int = Field(default=0, ge=0)
    failure_code: str | None = None
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None
    deadline_at: datetime

    model_config = ConfigDict(extra="forbid", frozen=True)

    @field_validator(
        "run_id",
        "task_id",
        "tenant_id",
        "target_scope",
        "project_id",
        "campaign_id",
        "failure_code",
    )
    @classmethod
    def validate_safe_identifier(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not _SAFE_IDENTIFIER.fullmatch(value):
            raise ValueError("identifier contains unsupported characters or is too long")
        return value

    @field_validator("request_fingerprint", mode="before")
    @classmethod
    def normalize_request_fingerprint(cls, value: Any) -> str:
        normalized = str(value).lower()
        if not _SHA256.fullmatch(normalized):
            raise ValueError("request_fingerprint must be a SHA-256 hex digest")
        return normalized

    @field_validator("idempotency_key")
    @classmethod
    def validate_idempotency_key_format(cls, value: str) -> str:
        if not _IDEMPOTENCY_KEY.fullmatch(value):
            raise ValueError("idempotency_key has an unsupported format")
        return value

    @field_validator("provider_handle")
    @classmethod
    def validate_provider_handle(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not _SAFE_PROVIDER_HANDLE.fullmatch(value):
            raise ValueError("provider_handle must be an opaque non-credential identifier")
        return value

    @field_validator(
        "created_at",
        "updated_at",
        "started_at",
        "completed_at",
        "deadline_at",
        "next_poll_at",
    )
    @classmethod
    def require_timezone(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("meta-run timestamps must be timezone-aware")
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def validate_consistency(self) -> Self:
        expected_key = deterministic_meta_run_idempotency_key(
            provider=self.provider,
            tenant_id=self.tenant_id,
            task_id=self.task_id,
            target_scope=self.target_scope,
            request_fingerprint=self.request_fingerprint,
        )
        if self.idempotency_key != expected_key:
            raise ValueError("idempotency_key does not match the immutable run identity")
        if self.updated_at < self.created_at:
            raise ValueError("updated_at must not precede created_at")
        if self.deadline_at <= self.created_at:
            raise ValueError("deadline_at must be later than created_at")
        maximum_deadline = self.created_at + timedelta(seconds=self.budget.max_runtime_seconds)
        if self.deadline_at > maximum_deadline:
            raise ValueError("deadline_at exceeds budget.max_runtime_seconds")
        if self.next_poll_at is not None and self.next_poll_at > self.deadline_at:
            raise ValueError("next_poll_at must not exceed deadline_at")
        if self.started_at is not None:
            if self.started_at < self.created_at or self.started_at > self.updated_at:
                raise ValueError("started_at is outside the run timeline")
        if self.completed_at is not None:
            if self.completed_at < self.created_at or self.completed_at > self.updated_at:
                raise ValueError("completed_at is outside the run timeline")

        terminal = self.phase in TERMINAL_META_RUN_PHASES
        if terminal:
            if self.completed_at is None:
                raise ValueError("terminal meta-run states require completed_at")
            if self.next_poll_at is not None:
                raise ValueError("terminal meta-run states cannot remain scheduled")
        elif self.completed_at is not None:
            raise ValueError("non-terminal meta-run states cannot have completed_at")

        if self.phase in {
            MetaRunPhase.RUNNING,
            MetaRunPhase.COLLECTING,
            MetaRunPhase.SUCCEEDED,
        }:
            if self.provider_handle is None:
                raise ValueError(f"{self.phase.value} requires provider_handle")
            if self.started_at is None:
                raise ValueError(f"{self.phase.value} requires started_at")

        if self.phase == MetaRunPhase.FAILED:
            if self.failure_code is None:
                raise ValueError("FAILED requires a non-secret failure_code")
        elif self.failure_code is not None:
            raise ValueError("failure_code is only valid for FAILED")

        if (
            self.budget.max_cost_usd is not None
            and self.consumed_cost_usd > self.budget.max_cost_usd
        ):
            raise ValueError("consumed_cost_usd exceeds the approved budget")
        return self

    @classmethod
    def create(
        cls,
        *,
        task_id: str,
        tenant_id: str,
        provider: MetaRunProvider | str,
        target_scope: str,
        request_fingerprint: str,
        budget: MetaRunBudget,
        run_id: str | None = None,
        project_id: str | None = None,
        campaign_id: str | None = None,
        deadline_at: datetime | None = None,
        next_poll_at: datetime | None = None,
        now: datetime | None = None,
    ) -> Self:
        created_at = _as_utc(now or datetime.now(UTC), field_name="now")
        normalized_provider = MetaRunProvider(provider)
        normalized_fingerprint = request_fingerprint.lower()
        deadline = deadline_at or created_at + timedelta(seconds=budget.max_runtime_seconds)
        first_poll = created_at if next_poll_at is None else next_poll_at
        idempotency_key = deterministic_meta_run_idempotency_key(
            provider=normalized_provider,
            tenant_id=tenant_id,
            task_id=task_id,
            target_scope=target_scope,
            request_fingerprint=normalized_fingerprint,
        )
        return cls(
            run_id=run_id or str(uuid4()),
            task_id=task_id,
            tenant_id=tenant_id,
            project_id=project_id,
            campaign_id=campaign_id,
            provider=normalized_provider,
            target_scope=target_scope,
            request_fingerprint=normalized_fingerprint,
            idempotency_key=idempotency_key,
            budget=budget,
            next_poll_at=first_poll,
            created_at=created_at,
            updated_at=created_at,
            deadline_at=deadline,
        )

    @property
    def is_terminal(self) -> bool:
        return self.phase in TERMINAL_META_RUN_PHASES

    @property
    def remote_run_name(self) -> str:
        """Возвращаю детерминированное несекретное имя для сверки у provider."""

        digest = self.idempotency_key.rsplit(":", 1)[-1]
        return f"orch-{self.provider.value}-{digest[:24]}"

    def transition(
        self,
        phase: MetaRunPhase | str,
        *,
        now: datetime | None = None,
        provider_handle: str | None | object = _UNSET,
        next_poll_at: datetime | None | object = _UNSET,
        consumed_cost_usd: Decimal | None = None,
        poll_observed: bool = False,
        failure_code: str | None = None,
    ) -> Self:
        target_phase = MetaRunPhase(phase)
        if target_phase not in _ALLOWED_TRANSITIONS[self.phase]:
            raise InvalidMetaRunTransition(
                f"transition {self.phase.value} -> {target_phase.value} is not allowed"
            )
        if failure_code is not None and target_phase != MetaRunPhase.FAILED:
            raise InvalidMetaRunTransition("failure_code is only valid for FAILED")

        changed_at = _as_utc(now or datetime.now(UTC), field_name="now")
        if changed_at < self.updated_at:
            raise InvalidMetaRunTransition("transition time precedes the current state")
        if changed_at >= self.deadline_at and target_phase not in {
            MetaRunPhase.EXPIRED,
            MetaRunPhase.FAILED,
            MetaRunPhase.CANCELLED,
        }:
            raise InvalidMetaRunTransition("deadline elapsed; transition to EXPIRED")

        handle = self.provider_handle if provider_handle is _UNSET else provider_handle
        if next_poll_at is _UNSET:
            scheduled_at = self.next_poll_at if target_phase == self.phase else None
        else:
            scheduled_at = next_poll_at
        if target_phase in TERMINAL_META_RUN_PHASES:
            scheduled_at = None

        started_at = self.started_at
        if target_phase == MetaRunPhase.RUNNING and started_at is None:
            started_at = changed_at
        completed_at = changed_at if target_phase in TERMINAL_META_RUN_PHASES else None
        new_cost = self.consumed_cost_usd if consumed_cost_usd is None else consumed_cost_usd

        candidate = MetaRunState.model_validate(
            {
                **self.model_dump(mode="python"),
                "phase": target_phase,
                "state_version": self.state_version + 1,
                "provider_handle": handle,
                "next_poll_at": scheduled_at,
                "poll_count": self.poll_count + (1 if poll_observed else 0),
                "failure_code": failure_code if target_phase == MetaRunPhase.FAILED else None,
                "consumed_cost_usd": new_cost,
                "started_at": started_at,
                "completed_at": completed_at,
                "updated_at": changed_at,
            }
        )
        self.validate_successor(candidate)
        return candidate

    def expire_if_due(self, *, now: datetime | None = None) -> Self:
        checked_at = _as_utc(now or datetime.now(UTC), field_name="now")
        if self.is_terminal or checked_at < self.deadline_at:
            return self
        return self.transition(MetaRunPhase.EXPIRED, now=checked_at)

    def validate_successor(self, candidate: "MetaRunState") -> None:
        """Проверяю неизменяемую identity, переход и монотонные поля CAS."""

        immutable_fields = (
            "schema_version",
            "run_id",
            "task_id",
            "tenant_id",
            "project_id",
            "campaign_id",
            "provider",
            "target_scope",
            "request_fingerprint",
            "idempotency_key",
            "budget",
            "created_at",
            "deadline_at",
        )
        if any(getattr(self, field) != getattr(candidate, field) for field in immutable_fields):
            raise InvalidMetaRunTransition("immutable meta-run identity was modified")
        if candidate.state_version != self.state_version + 1:
            raise InvalidMetaRunTransition("successor state_version must increment by exactly one")
        if candidate.phase not in _ALLOWED_TRANSITIONS[self.phase]:
            raise InvalidMetaRunTransition(
                f"transition {self.phase.value} -> {candidate.phase.value} is not allowed"
            )
        if candidate.updated_at < self.updated_at:
            raise InvalidMetaRunTransition("updated_at must be monotonic")
        if candidate.consumed_cost_usd < self.consumed_cost_usd:
            raise InvalidMetaRunTransition("consumed_cost_usd cannot decrease")
        if candidate.poll_count not in {self.poll_count, self.poll_count + 1}:
            raise InvalidMetaRunTransition("poll_count may increase by at most one per transition")
        if self.started_at is not None and candidate.started_at != self.started_at:
            raise InvalidMetaRunTransition("started_at is immutable once set")
        if self.provider_handle is not None and candidate.provider_handle != self.provider_handle:
            raise InvalidMetaRunTransition("provider_handle is immutable once set")
