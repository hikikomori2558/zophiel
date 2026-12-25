from __future__ import annotations

import hashlib
import json
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from typing import Any, Generic, Literal, TypeVar

try:
    from enum import StrEnum
except ImportError:  # Python < 3.11; pyproject.toml требует >=3.11, оставляю для разработки
    from enum import Enum

    class StrEnum(str, Enum):  # type: ignore[no-redef]
        pass
from uuid import uuid4

UTC = timezone.utc

from pydantic import (
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    TypeAdapter,
    field_validator,
    model_validator,
)


_JSON_VALUE_ADAPTER = TypeAdapter(
    JsonValue,
    config=ConfigDict(allow_inf_nan=False),
)
_RESERVED_PROVENANCE_FIELDS = frozenset(
    {
        "schema_version",
        "observation_id",
        "task_id",
        "parser_type",
        "tenant_id",
        "project_id",
        "campaign_id",
        "authorization_scope",
        "correlation_id",
        "source_url",
        "observed_at",
        "scraped_at",
        "raw_data",
        "data",
        "source_media_type",
        "source_schema",
        "normalization_state",
        "tool_revision",
        "tool_image_digest",
        "sensitivity",
        "retention_until",
        "artifacts",
        "acquisition_parameters",
        "content_hash",
    }
)


def _validated_json_object(value: Any, *, field_name: str) -> dict[str, JsonValue]:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    validated = _JSON_VALUE_ADAPTER.validate_python(value, strict=True)
    if not isinstance(validated, dict):
        raise ValueError(f"{field_name} must be a JSON object")
    return validated


def _canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def _reject_url_userinfo(value: AnyHttpUrl, *, field_name: str) -> None:
    if value.username is not None or value.password is not None:
        raise ValueError(f"{field_name} must not contain username or password")


def _require_timezone(value: datetime | None, *, field_name: str) -> datetime | None:
    if value is not None and value.utcoffset() is None:
        raise ValueError(f"{field_name} must include a timezone")
    return value


def _reject_reserved_provenance_fields(
    value: dict[str, JsonValue],
    *,
    field_name: str,
) -> None:
    overlap = sorted(_RESERVED_PROVENANCE_FIELDS.intersection(value))
    if overlap:
        raise ValueError(
            f"{field_name} must not shadow top-level contract fields: {overlap}"
        )


class WorkerStatus(StrEnum):
    STARTING = "STARTING"
    IDLE = "IDLE"
    RUNNING = "RUNNING"
    DRAINING = "DRAINING"
    CRASHED = "CRASHED"
    DEGRADED_PROXY = "DEGRADED_PROXY"
    BLOCKED_BY_ANTIBOT = "BLOCKED_BY_ANTIBOT"
    STOPPED = "STOPPED"


class ProxyMode(StrEnum):
    STATELESS = "stateless"
    STICKY = "sticky"


class NormalizationState(StrEnum):
    """Состояние семантической обработки результата получения данных.

    Я создаю здесь только наблюдения с сохранением исходного представления.
    Канонические сущности, ключи идентичности, confidence и межисточниковое
    слияние принадлежат нижестоящему слою извлечения сущностей.
    """

    RAW = "raw"


class DataSensitivity(StrEnum):
    INTERNAL = "internal"
    RESTRICTED = "restricted"


class AccessChallengeState(StrEnum):
    """Состояние припаркованного CAPTCHA/anti-bot-барьера.

    Я не храню здесь ответ CAPTCHA, cookie или учётные данные. Оператор
    разрешает точное действие через отдельный ``ApprovalLease``.
    """

    WAITING_OPERATOR = "waiting_operator"


class ApprovalCapability(StrEnum):
    """Ограниченное действие, которое я разрешаю одним lease."""

    CHALLENGE_RESUME = "challenge.resume"


class ApprovalRequestState(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    DENIED = "denied"
    EXPIRED = "expired"


class ApprovalLeaseState(StrEnum):
    ACTIVE = "active"
    BOUND = "bound"
    CONSUMED = "consumed"
    REVOKED = "revoked"


class ApprovalBinding(BaseModel):
    """Несекретная привязка задачи к уже выданному разрешению."""

    approval_id: str = Field(min_length=1, max_length=128)
    capability: ApprovalCapability
    task_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    expires_at: datetime

    model_config = ConfigDict(extra="forbid")

    @field_validator("expires_at")
    @classmethod
    def timezone_aware_expiry(cls, value: datetime) -> datetime:
        checked = _require_timezone(value, field_name="approval expiry")
        assert checked is not None
        return checked


class ArtifactRef(BaseModel):
    kind: str
    uri: str
    content_type: str
    size_bytes: int = Field(ge=0)
    original_size_bytes: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    truncated: bool = False
    sensitivity: DataSensitivity = DataSensitivity.INTERNAL
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def validate_sizes(self) -> "ArtifactRef":
        if self.original_size_bytes < self.size_bytes:
            raise ValueError("original_size_bytes must not be smaller than size_bytes")
        if self.truncated and self.original_size_bytes <= self.size_bytes:
            raise ValueError("truncated artifact must have a larger original size")
        if not self.truncated and self.original_size_bytes != self.size_bytes:
            raise ValueError("complete artifact must have equal stored and original sizes")
        return self


class ScrapeTask(BaseModel):
    """Входной контракт, который я передаю worker-у парсера."""

    schema_version: Literal[1] = 1
    task_id: str = Field(default_factory=lambda: str(uuid4()))
    target_url: AnyHttpUrl
    parser_type: str
    tenant_id: str = "default"
    project_id: str | None = None
    campaign_id: str | None = None
    domain: str | None = None
    correlation_id: str | None = None
    priority: int = 100
    attempt: int = 1
    max_attempts: int = 3
    deadline_at: datetime | None = None
    dedupe_key: str | None = None
    proxy_mode: ProxyMode = ProxyMode.STATELESS
    proxy_session_id: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    payload: dict[str, JsonValue] = Field(default_factory=dict)
    approval: ApprovalBinding | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    @field_validator("tenant_id", "parser_type")
    @classmethod
    def non_empty_identifier(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("identifier must not be empty")
        return value

    @model_validator(mode="after")
    def populate_domain(self) -> "ScrapeTask":
        _reject_url_userinfo(self.target_url, field_name="target_url")
        _validated_json_object(self.payload, field_name="payload")
        if self.domain:
            self.domain = self.domain.lower().strip()
        else:
            self.domain = self.target_url.host.lower() if self.target_url.host else None
        return self


class ScrapedRecord(BaseModel):
    """Строгий выходной контракт с сохранением представления источника.

    ``data`` содержит структурно декодированный вывод инструмента, а не
    каноническую сущность. Семантической нормализацией и разрешением сущностей
    владеет нижестоящий слой извлечения.
    """

    schema_version: Literal[1] = 1
    task_id: str
    parser_type: str
    tenant_id: str = "default"
    project_id: str | None = None
    campaign_id: str | None = None
    authorization_scope: str | None = Field(
        default=None,
        pattern=r"^v1-[a-f0-9]{64}$",
    )
    correlation_id: str | None = None
    source_url: AnyHttpUrl
    scraped_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    data: dict[str, JsonValue]
    source_media_type: str = "application/json"
    source_schema: str | None = None
    normalization_state: NormalizationState = NormalizationState.RAW
    tool_revision: str | None = None
    tool_image_digest: str | None = Field(
        default=None,
        pattern=r"^sha256:[a-f0-9]{64}$",
    )
    sensitivity: DataSensitivity = DataSensitivity.INTERNAL
    retention_until: datetime | None = None
    artifacts: list[ArtifactRef] = Field(default_factory=list)
    acquisition_parameters: dict[str, JsonValue] = Field(default_factory=dict)
    metadata: dict[str, JsonValue] = Field(default_factory=dict)
    content_hash: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    @field_validator("scraped_at", "retention_until")
    @classmethod
    def timezone_aware_timestamps(cls, value: datetime | None) -> datetime | None:
        return _require_timezone(value, field_name="scraped record timestamp")

    @model_validator(mode="after")
    def compute_content_hash(self) -> "ScrapedRecord":
        _reject_url_userinfo(self.source_url, field_name="source_url")
        data = _validated_json_object(self.data, field_name="data")
        _validated_json_object(self.acquisition_parameters, field_name="acquisition_parameters")
        metadata = _validated_json_object(self.metadata, field_name="metadata")
        _reject_reserved_provenance_fields(metadata, field_name="metadata")
        expected = hashlib.sha256(_canonical_json_bytes(data)).hexdigest()
        if self.content_hash is not None and self.content_hash != expected:
            raise ValueError("content_hash does not match data")
        self.content_hash = expected
        return self

    def to_raw_observation(self) -> "RawObservationEnvelope":
        data = self.data.model_dump(mode="json") if isinstance(self.data, BaseModel) else self.data
        return RawObservationEnvelope(
            task_id=self.task_id,
            parser_type=self.parser_type,
            tenant_id=self.tenant_id,
            project_id=self.project_id,
            campaign_id=self.campaign_id,
            authorization_scope=self.authorization_scope,
            correlation_id=self.correlation_id,
            source_url=self.source_url,
            observed_at=self.scraped_at,
            raw_data=data,
            source_media_type=self.source_media_type,
            source_schema=self.source_schema,
            tool_revision=self.tool_revision,
            tool_image_digest=self.tool_image_digest,
            sensitivity=self.sensitivity,
            retention_until=self.retention_until,
            artifacts=self.artifacts,
            acquisition_parameters=self.acquisition_parameters,
            provenance=self.metadata,
        )


class RawObservationEnvelope(BaseModel):
    """Версионированный конверт передачи до семантической нормализации.

    Я намеренно сохраняю tenant context и provenance авторизации при переходе
    между репозиториями. Downstream-проектор вправе создать ``RawDocument``
    только после выбора явной схемы сущности, security mapping и независимо
    доверенного решения об авторизации.
    """

    schema_version: Literal[1] = 1
    observation_id: str | None = Field(
        default=None,
        pattern=r"^sha256:[a-f0-9]{64}$",
    )
    task_id: str
    parser_type: str
    tenant_id: str = "default"
    project_id: str | None = None
    campaign_id: str | None = None
    authorization_scope: str | None = Field(
        default=None,
        pattern=r"^v1-[a-f0-9]{64}$",
    )
    correlation_id: str | None = None
    source_url: AnyHttpUrl
    observed_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    raw_data: dict[str, JsonValue]
    source_media_type: str = "application/json"
    source_schema: str | None = None
    normalization_state: NormalizationState = NormalizationState.RAW
    tool_revision: str | None = None
    tool_image_digest: str | None = Field(
        default=None,
        pattern=r"^sha256:[a-f0-9]{64}$",
    )
    sensitivity: DataSensitivity = DataSensitivity.INTERNAL
    retention_until: datetime | None = None
    artifacts: list[ArtifactRef] = Field(default_factory=list)
    acquisition_parameters: dict[str, JsonValue] = Field(default_factory=dict)
    provenance: dict[str, JsonValue] = Field(default_factory=dict)
    content_hash: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    @field_validator("observed_at", "retention_until")
    @classmethod
    def timezone_aware_timestamps(cls, value: datetime | None) -> datetime | None:
        return _require_timezone(value, field_name="raw observation timestamp")

    @model_validator(mode="after")
    def populate_content_identity(self) -> "RawObservationEnvelope":
        _reject_url_userinfo(self.source_url, field_name="source_url")
        raw_data = _validated_json_object(self.raw_data, field_name="raw_data")
        acquisition_parameters = _validated_json_object(
            self.acquisition_parameters,
            field_name="acquisition_parameters",
        )
        provenance = _validated_json_object(self.provenance, field_name="provenance")
        _reject_reserved_provenance_fields(provenance, field_name="provenance")
        artifact_identities = sorted(
            (
                {
                    "kind": artifact.kind,
                    "content_type": artifact.content_type,
                    "size_bytes": artifact.size_bytes,
                    "original_size_bytes": artifact.original_size_bytes,
                    "sha256": artifact.sha256,
                    "truncated": artifact.truncated,
                }
                for artifact in self.artifacts
            ),
            key=lambda item: _canonical_json_bytes(item),
        )
        payload = {
            "parser_type": self.parser_type,
            "source_url": str(self.source_url),
            "raw_data": raw_data,
            "acquisition_parameters": acquisition_parameters,
            "source_media_type": self.source_media_type,
            "source_schema": self.source_schema,
            "tool_revision": self.tool_revision,
            "artifacts": artifact_identities,
        }
        expected_hash = hashlib.sha256(_canonical_json_bytes(payload)).hexdigest()
        if self.content_hash is not None and self.content_hash != expected_hash:
            raise ValueError("content_hash does not match raw observation content")
        self.content_hash = expected_hash
        expected_id = f"sha256:{expected_hash}"
        if self.observation_id is not None and self.observation_id != expected_id:
            raise ValueError("observation_id does not match content_hash")
        self.observation_id = expected_id
        return self


DataT = TypeVar("DataT", bound=BaseModel)


class TypedScrapedRecord(ScrapedRecord, Generic[DataT]):
    """Типизированный вариант ``ScrapedRecord`` для известной выходной схемы.

    Пример::

        class CompanyProfileData(BaseModel):
            title: str
            industry: str | None = None

        class CompanyProfileRecord(TypedScrapedRecord[CompanyProfileData]):
            pass
    """

    data: DataT  # type: ignore[assignment]


class WorkerMetrics(BaseModel):
    worker_id: str | None = None
    parser_type: str
    total_scraped: int = 0
    failed_attempts: int = 0
    consecutive_session_errors: int = 0
    current_status: WorkerStatus = WorkerStatus.IDLE
    last_error: str | None = None
    last_run_seconds: float | None = None
    last_seen_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class TaskFailure(BaseModel):
    schema_version: Literal[1] = 1
    task: ScrapeTask
    error_type: str
    error_message: str
    retryable: bool
    failed_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    worker_id: str | None = None
    stream_message_id: str | None = None
    artifacts: list[ArtifactRef] = Field(default_factory=list)


class AccessChallenge(BaseModel):
    """Интерактивный барьер, припаркованный до явного аудируемого решения."""

    schema_version: Literal[1] = 1
    state: Literal[AccessChallengeState.WAITING_OPERATOR] = (
        AccessChallengeState.WAITING_OPERATOR
    )
    task: ScrapeTask
    source_id: str | None = None
    challenge_type: Literal["captcha", "rate_limit", "access_challenge"] = (
        "access_challenge"
    )
    reason: str
    detected_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    expires_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC) + timedelta(hours=24)
    )
    worker_id: str | None = None
    source_stream_message_id: str | None = None
    artifacts: list[ArtifactRef] = Field(default_factory=list)

    model_config = ConfigDict(extra="forbid")

    @field_validator("detected_at", "expires_at")
    @classmethod
    def timezone_aware_timestamps(cls, value: datetime) -> datetime:
        checked = _require_timezone(value, field_name="access challenge timestamp")
        assert checked is not None
        return checked

    @model_validator(mode="after")
    def validate_challenge(self) -> "AccessChallenge":
        if self.expires_at < self.detected_at:
            raise ValueError("access challenge expires_at cannot precede detected_at")
        if self.task.proxy_session_id and self.task.proxy_mode != ProxyMode.STICKY:
            raise ValueError("challenge task proxy_session_id requires sticky proxy mode")
        return self


class OperatorApprovalRequest(BaseModel):
    """Запрос оператору: какое именно действие система хочет разрешить и зачем."""

    schema_version: Literal[1] = 1
    request_id: str = Field(default_factory=lambda: str(uuid4()))
    challenge_message_id: str = Field(min_length=1, max_length=128)
    task_id: str = Field(min_length=1, max_length=128)
    tenant_id: str = Field(min_length=1, max_length=256)
    capability: ApprovalCapability = ApprovalCapability.CHALLENGE_RESUME
    target_scope: str | None = Field(
        default=None,
        pattern=r"^v1-[a-f0-9]{64}$",
    )
    task_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    purpose: str = Field(min_length=8, max_length=1_000)
    requested_by: str = Field(min_length=1, max_length=256)
    requested_lease_ttl_seconds: int = Field(default=300, ge=60, le=3_600)
    requested_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    expires_at: datetime
    state: ApprovalRequestState = ApprovalRequestState.PENDING
    approved_by: str | None = Field(default=None, max_length=256)
    approved_at: datetime | None = None
    approval_id: str | None = Field(default=None, max_length=128)
    denied_by: str | None = Field(default=None, max_length=256)
    denied_at: datetime | None = None
    denial_reason: str | None = Field(default=None, min_length=8, max_length=1_000)

    model_config = ConfigDict(extra="forbid")

    @field_validator("requested_at", "expires_at", "approved_at", "denied_at")
    @classmethod
    def timezone_aware_timestamps(cls, value: datetime | None) -> datetime | None:
        return _require_timezone(value, field_name="approval request timestamp")

    @model_validator(mode="after")
    def validate_state(self) -> "OperatorApprovalRequest":
        if self.expires_at <= self.requested_at:
            raise ValueError("approval request expires_at must follow requested_at")
        approval_fields = (self.approved_by, self.approved_at, self.approval_id)
        denial_fields = (self.denied_by, self.denied_at, self.denial_reason)
        if self.state == ApprovalRequestState.APPROVED:
            if any(value is None for value in approval_fields):
                raise ValueError("approved request requires approver, timestamp and approval_id")
            if any(value is not None for value in denial_fields):
                raise ValueError("approved request must not carry denial fields")
        elif self.state == ApprovalRequestState.DENIED:
            if any(value is None for value in denial_fields):
                raise ValueError("denied request requires actor, timestamp and reason")
            if any(value is not None for value in approval_fields):
                raise ValueError("denied request must not carry approval fields")
        elif any(value is not None for value in (*approval_fields, *denial_fields)):
            raise ValueError("pending or expired request must not carry decision fields")
        return self


class ApprovalLease(BaseModel):
    """Короткоживущее и ограниченное разрешение на одно точное действие."""

    schema_version: Literal[1] = 1
    approval_id: str = Field(default_factory=lambda: str(uuid4()))
    request_id: str = Field(min_length=1, max_length=128)
    challenge_message_id: str = Field(min_length=1, max_length=128)
    task_id: str = Field(min_length=1, max_length=128)
    tenant_id: str = Field(min_length=1, max_length=256)
    capability: ApprovalCapability
    target_scope: str | None = Field(
        default=None,
        pattern=r"^v1-[a-f0-9]{64}$",
    )
    task_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    purpose: str = Field(min_length=8, max_length=1_000)
    approved_by: str = Field(min_length=1, max_length=256)
    policy_version: str = Field(default="approval-v1", min_length=1, max_length=128)
    issued_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    expires_at: datetime
    max_uses: Literal[1] = 1
    state: ApprovalLeaseState = ApprovalLeaseState.ACTIVE
    bound_stream_message_id: str | None = Field(default=None, max_length=128)
    consumed_at: datetime | None = None
    revoked_at: datetime | None = None
    revoked_by: str | None = Field(default=None, max_length=256)
    revoke_reason: str | None = Field(default=None, max_length=1_000)
    signature_algorithm: Literal["hmac-sha256"] = "hmac-sha256"
    signature: str = Field(pattern=r"^[a-f0-9]{64}$")

    model_config = ConfigDict(extra="forbid")

    @field_validator("issued_at", "expires_at", "consumed_at", "revoked_at")
    @classmethod
    def timezone_aware_timestamps(cls, value: datetime | None) -> datetime | None:
        return _require_timezone(value, field_name="approval lease timestamp")

    @model_validator(mode="after")
    def validate_state(self) -> "ApprovalLease":
        if self.expires_at <= self.issued_at:
            raise ValueError("approval lease expires_at must follow issued_at")
        if self.state == ApprovalLeaseState.ACTIVE:
            if any(
                value is not None
                for value in (
                    self.bound_stream_message_id,
                    self.consumed_at,
                    self.revoked_at,
                    self.revoked_by,
                    self.revoke_reason,
                )
            ):
                raise ValueError("active approval lease must not carry terminal fields")
        elif self.state == ApprovalLeaseState.BOUND:
            if (
                self.bound_stream_message_id is None
                or self.consumed_at is not None
                or any(
                    value is not None
                    for value in (self.revoked_at, self.revoked_by, self.revoke_reason)
                )
            ):
                raise ValueError("bound approval lease requires stream binding only")
        elif self.state == ApprovalLeaseState.CONSUMED:
            if (
                self.bound_stream_message_id is None
                or self.consumed_at is None
                or any(
                    value is not None
                    for value in (self.revoked_at, self.revoked_by, self.revoke_reason)
                )
            ):
                raise ValueError("consumed approval lease requires binding and timestamp")
        elif self.state == ApprovalLeaseState.REVOKED:
            if (
                self.revoked_at is None
                or self.revoked_by is None
                or not self.revoke_reason
                or self.consumed_at is not None
            ):
                raise ValueError("revoked approval lease requires actor, timestamp and reason")
        return self


class ProxyFeedbackAction(StrEnum):
    BAN_IP = "ban_ip"
    DOWNRANK_IP = "downrank_ip"
    RELEASE_SESSION = "release_session"


class ProxyFeedbackEvent(BaseModel):
    schema_version: Literal[1] = 1
    action: ProxyFeedbackAction
    task_id: str
    parser_type: str
    tenant_id: str = "default"
    domain: str | None = None
    proxy_session_id: str | None = None
    error_type: str | None = None
    reason: str | None = None
    emitted_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class WorkerHeartbeat(BaseModel):
    schema_version: Literal[1] = 1
    worker_id: str
    parser_type: str
    status: WorkerStatus
    pid: int
    hostname: str
    concurrency: int
    emitted_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    metrics: WorkerMetrics


class ProxyReadiness(BaseModel):
    ok: bool
    active: int = 0
    connect_capable: int = 0
    success_rate: float | None = None
    consecutive_failures: int = 0
    raw: dict[str, Any] = Field(default_factory=dict)
