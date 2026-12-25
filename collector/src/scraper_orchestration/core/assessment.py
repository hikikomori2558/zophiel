"""Контракты zero-touch корреляции санкционированных проверок.

Этот модуль не подавляет telemetry и не делает сетевое действие «невидимым».
Он доказывает, что уже полученное security-событие точно относится к заранее
подписанному AssessmentRun. Любое несовпадение остаётся обычным инцидентом.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import UUID

try:
    from enum import StrEnum
except ImportError:  # Python < 3.11; fallback для локального legacy runner
    from enum import Enum

    class StrEnum(str, Enum):  # type: ignore[no-redef]
        pass

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


_SHA256_DIGEST_PATTERN = r"^sha256:[0-9a-f]{64}$"
_SIGNATURE_PATTERN = r"^[a-f0-9]{64}$"


def _canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def _require_timezone(value: datetime, *, field_name: str) -> datetime:
    if value.utcoffset() is None:
        raise ValueError(f"{field_name} must include a timezone")
    return value


class AssessmentMode(StrEnum):
    PASSIVE_INVENTORY = "PASSIVE_INVENTORY"
    LOW_IMPACT_ACTIVE = "LOW_IMPACT_ACTIVE"
    DETECTION_VALIDATION = "DETECTION_VALIDATION"


class AssessmentDisposition(StrEnum):
    ASSESSMENT_CONTEXT_MATCH = "ASSESSMENT_CONTEXT_MATCH"
    SECURITY_INCIDENT = "SECURITY_INCIDENT"


class AssessmentAlertAction(StrEnum):
    PRESERVE_SECURITY_ALERT = "PRESERVE_SECURITY_ALERT"


class AssessmentRunManifest(BaseModel):
    """Подписанный manifest одного ограниченного запуска.

    ``approved_egress_identities`` содержит логические идентификаторы из
    утверждённого registry, а не proxy URL или credentials.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = 1
    run_id: UUID
    mode: AssessmentMode
    tenant_id: str = Field(min_length=1, max_length=128)
    project_id: str = Field(min_length=1, max_length=128)
    contract_id: str = Field(min_length=1, max_length=128)
    grant_id: str = Field(min_length=1, max_length=128)
    plan_digest: str = Field(pattern=_SHA256_DIGEST_PATTERN)
    target_manifest_digest: str = Field(pattern=_SHA256_DIGEST_PATTERN)
    probe_profile_digest: str = Field(pattern=_SHA256_DIGEST_PATTERN)
    starts_at: datetime
    ends_at: datetime
    approved_egress_identities: tuple[str, ...] = Field(
        min_length=1,
        max_length=64,
    )
    expected_telemetry_classes: tuple[str, ...] = Field(
        min_length=1,
        max_length=128,
    )
    max_correlated_events: int = Field(gt=0, le=10_000_000)
    max_event_lateness_seconds: int = Field(ge=0, le=3600)
    revocation_epoch: int = Field(ge=0)
    key_id: str = Field(min_length=1, max_length=256)
    signature_algorithm: Literal["hmac-sha256"] = "hmac-sha256"
    signature: str = Field(pattern=_SIGNATURE_PATTERN)

    @field_validator("starts_at", "ends_at")
    @classmethod
    def validate_timestamps(cls, value: datetime, info) -> datetime:
        return _require_timezone(value, field_name=info.field_name)

    @field_validator("approved_egress_identities", "expected_telemetry_classes")
    @classmethod
    def require_unique_non_empty_values(
        cls,
        value: tuple[str, ...],
    ) -> tuple[str, ...]:
        if any(not item or item != item.strip() for item in value):
            raise ValueError(
                "values must be non-empty and must not contain outer whitespace"
            )
        if len(set(value)) != len(value):
            raise ValueError("values must be unique")
        return value

    @model_validator(mode="after")
    def validate_window(self) -> "AssessmentRunManifest":
        if self.ends_at <= self.starts_at:
            raise ValueError("ends_at must be later than starts_at")
        return self


class AssessmentTelemetryEvent(BaseModel):
    """Минимизированное событие для корреляции.

    ``claimed_run_id`` — недоверенная подсказка от integration layer. Она не
    даёт право на классификацию без остальных точных совпадений.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    event_id: str = Field(min_length=1, max_length=256)
    tenant_id: str = Field(min_length=1, max_length=128)
    telemetry_source_id: str = Field(min_length=1, max_length=256)
    observed_at: datetime
    received_at: datetime
    egress_identity: str = Field(min_length=1, max_length=256)
    target: str = Field(min_length=1, max_length=512)
    telemetry_class: str = Field(min_length=1, max_length=256)
    claimed_run_id: UUID | None = None

    @field_validator("observed_at", "received_at")
    @classmethod
    def validate_event_timestamp(cls, value: datetime, info) -> datetime:
        return _require_timezone(value, field_name=info.field_name)

    @model_validator(mode="after")
    def validate_ingestion_order(self) -> "AssessmentTelemetryEvent":
        if self.received_at < self.observed_at:
            raise ValueError("received_at must not be earlier than observed_at")
        return self


class AssessmentCorrelationResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    event_id: str
    disposition: AssessmentDisposition
    alert_action: Literal[AssessmentAlertAction.PRESERVE_SECURITY_ALERT] = (
        AssessmentAlertAction.PRESERVE_SECURITY_ALERT
    )
    run_id: UUID | None = None
    reason_codes: tuple[str, ...]


class AssessmentManifestSigner:
    """Локальная HMAC-реализация для текущего single-control-plane baseline.

    Production issuer должен заменить её на KMS/HSM asymmetric signer. Wire
    contract намеренно отделён от функции correlation, чтобы такая замена не
    затронула правила классификации событий.
    """

    def __init__(self, key: str | bytes, *, key_id: str) -> None:
        key_bytes = key.encode("utf-8") if isinstance(key, str) else key
        if len(key_bytes) < 32:
            raise ValueError(
                "assessment signing key must contain at least 32 bytes"
            )
        if not key_id:
            raise ValueError("assessment key_id must not be empty")
        self._key = key_bytes
        self._key_id = key_id

    @staticmethod
    def signing_payload(manifest: AssessmentRunManifest) -> dict[str, Any]:
        return manifest.model_dump(mode="json", exclude={"signature"})

    def signature_for(self, manifest: AssessmentRunManifest) -> str:
        return hmac.new(
            self._key,
            _canonical_json_bytes(self.signing_payload(manifest)),
            hashlib.sha256,
        ).hexdigest()

    def sign(self, manifest: AssessmentRunManifest) -> AssessmentRunManifest:
        if manifest.key_id != self._key_id:
            raise ValueError("manifest key_id does not match signer key_id")
        return manifest.model_copy(
            update={"signature": self.signature_for(manifest)}
        )

    def verify(self, manifest: AssessmentRunManifest) -> bool:
        if manifest.key_id != self._key_id:
            return False
        return hmac.compare_digest(
            self.signature_for(manifest),
            manifest.signature,
        )


ScopeMatcher = Callable[[str, str], bool]
ManifestProvider = Callable[[AssessmentTelemetryEvent], Iterable[AssessmentRunManifest]]


class AssessmentCorrelator:
    """Fail-closed correlation одного security event с manifest-ом run-а."""

    def __init__(
        self,
        signer: AssessmentManifestSigner,
        scope_matcher: ScopeMatcher,
        manifest_provider: ManifestProvider,
    ) -> None:
        self._signer = signer
        self._scope_matcher = scope_matcher
        self._manifest_provider = manifest_provider

    def _evaluate_candidate(
        self,
        manifest: AssessmentRunManifest,
        event: AssessmentTelemetryEvent,
        *,
        current_revocation_epoch: int,
    ) -> AssessmentCorrelationResult:
        reasons: list[str] = []

        if not self._signer.verify(manifest):
            reasons.append("INVALID_MANIFEST_SIGNATURE")
        if manifest.revocation_epoch != current_revocation_epoch:
            reasons.append("STALE_REVOCATION_EPOCH")
        if event.tenant_id != manifest.tenant_id:
            reasons.append("TENANT_MISMATCH")
        if not (manifest.starts_at <= event.observed_at < manifest.ends_at):
            reasons.append("OUTSIDE_RUN_WINDOW")
        latest_received_at = manifest.ends_at + timedelta(
            seconds=manifest.max_event_lateness_seconds
        )
        if event.received_at > latest_received_at:
            reasons.append("EVENT_ARRIVED_TOO_LATE")
        if event.egress_identity not in manifest.approved_egress_identities:
            reasons.append("EGRESS_IDENTITY_MISMATCH")
        if event.telemetry_class not in manifest.expected_telemetry_classes:
            reasons.append("UNEXPECTED_TELEMETRY_CLASS")
        if event.claimed_run_id is not None and event.claimed_run_id != manifest.run_id:
            reasons.append("CLAIMED_RUN_ID_MISMATCH")
        try:
            target_matches = self._scope_matcher(
                manifest.target_manifest_digest,
                event.target,
            )
        except Exception:  # Integration failure must never authorize an event.
            target_matches = False
            reasons.append("SCOPE_MATCHER_ERROR")
        if target_matches is not True:
            reasons.append("TARGET_OUT_OF_SCOPE")
        if reasons:
            return AssessmentCorrelationResult(
                event_id=event.event_id,
                disposition=AssessmentDisposition.SECURITY_INCIDENT,
                run_id=None,
                reason_codes=tuple(reasons),
            )

        return AssessmentCorrelationResult(
            event_id=event.event_id,
            disposition=AssessmentDisposition.ASSESSMENT_CONTEXT_MATCH,
            run_id=manifest.run_id,
            reason_codes=("EXACT_SIGNED_RUN_CONTEXT_MATCH",),
        )

    def correlate_event(
        self,
        event: AssessmentTelemetryEvent,
        *,
        revocation_epochs_by_grant: Mapping[str, int],
    ) -> AssessmentCorrelationResult:
        """Require exactly one matching manifest.

        SIEM events without a trustworthy run ID can overlap several active
        windows. Such ambiguity must remain an incident instead of letting the
        caller choose the most convenient manifest.
        """

        try:
            manifests = tuple(self._manifest_provider(event))
        except Exception:
            return AssessmentCorrelationResult(
                event_id=event.event_id,
                disposition=AssessmentDisposition.SECURITY_INCIDENT,
                run_id=None,
                reason_codes=("MANIFEST_PROVIDER_ERROR",),
            )

        matches: list[AssessmentCorrelationResult] = []
        evaluations: list[AssessmentCorrelationResult] = []
        for manifest in manifests:
            result = self._evaluate_candidate(
                manifest,
                event,
                current_revocation_epoch=revocation_epochs_by_grant.get(
                    manifest.grant_id,
                    -1,
                ),
            )
            evaluations.append(result)
            if result.disposition == AssessmentDisposition.ASSESSMENT_CONTEXT_MATCH:
                matches.append(result)

        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            return AssessmentCorrelationResult(
                event_id=event.event_id,
                disposition=AssessmentDisposition.SECURITY_INCIDENT,
                run_id=None,
                reason_codes=("AMBIGUOUS_SIGNED_RUN_MATCH",),
            )
        if len(evaluations) == 1:
            return evaluations[0]
        return AssessmentCorrelationResult(
            event_id=event.event_id,
            disposition=AssessmentDisposition.SECURITY_INCIDENT,
            run_id=None,
            reason_codes=("NO_EXACT_SIGNED_RUN_MATCH",),
        )
