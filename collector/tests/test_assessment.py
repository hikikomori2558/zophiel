from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from pydantic import ValidationError

from scraper_orchestration.core.assessment import (
    AssessmentAlertAction,
    AssessmentCorrelator,
    AssessmentDisposition,
    AssessmentManifestSigner,
    AssessmentMode,
    AssessmentRunManifest,
    AssessmentTelemetryEvent,
)


UTC = timezone.utc
SIGNING_KEY = "a" * 32
KEY_ID = "assessment-dev-v1"
DIGEST_A = "sha256:" + "a" * 64
DIGEST_B = "sha256:" + "b" * 64
DIGEST_C = "sha256:" + "c" * 64


def _manifest(**updates) -> AssessmentRunManifest:
    now = datetime(2026, 7, 16, 10, 0, tzinfo=UTC)
    values = {
        "run_id": uuid4(),
        "mode": AssessmentMode.LOW_IMPACT_ACTIVE,
        "tenant_id": "tenant-a",
        "project_id": "project-a",
        "contract_id": "contract-a",
        "grant_id": "grant-a",
        "plan_digest": DIGEST_A,
        "target_manifest_digest": DIGEST_B,
        "probe_profile_digest": DIGEST_C,
        "starts_at": now,
        "ends_at": now + timedelta(minutes=30),
        "approved_egress_identities": ("egress-primary",),
        "expected_telemetry_classes": ("tls_probe", "http_safe_probe"),
        "max_correlated_events": 100,
        "max_event_lateness_seconds": 120,
        "revocation_epoch": 7,
        "key_id": KEY_ID,
        "signature": "0" * 64,
    }
    values.update(updates)
    unsigned = AssessmentRunManifest.model_validate(values)
    return AssessmentManifestSigner(SIGNING_KEY, key_id=KEY_ID).sign(unsigned)


def _event(manifest: AssessmentRunManifest, **updates) -> AssessmentTelemetryEvent:
    values = {
        "event_id": "event-1",
        "tenant_id": manifest.tenant_id,
        "telemetry_source_id": "siem-connector-a",
        "observed_at": manifest.starts_at + timedelta(minutes=1),
        "received_at": manifest.starts_at + timedelta(minutes=1, seconds=5),
        "egress_identity": "egress-primary",
        "target": "203.0.113.10:443",
        "telemetry_class": "tls_probe",
        "claimed_run_id": manifest.run_id,
    }
    values.update(updates)
    return AssessmentTelemetryEvent.model_validate(values)


def _correlator(
    manifests,
    *,
    target_allowed: bool = True,
) -> AssessmentCorrelator:
    return AssessmentCorrelator(
        AssessmentManifestSigner(SIGNING_KEY, key_id=KEY_ID),
        lambda _digest, _target: target_allowed,
        lambda _event: manifests,
    )


def _correlate_one(
    manifest: AssessmentRunManifest,
    event: AssessmentTelemetryEvent,
    *,
    current_revocation_epoch: int = 7,
):
    return _correlator([manifest]).correlate_event(
        event,
        revocation_epochs_by_grant={
            manifest.grant_id: current_revocation_epoch,
        },
    )


def test_exact_signed_run_match_is_authorized_assessment() -> None:
    manifest = _manifest()

    result = _correlate_one(manifest, _event(manifest))

    assert result.disposition == AssessmentDisposition.ASSESSMENT_CONTEXT_MATCH
    assert result.alert_action == AssessmentAlertAction.PRESERVE_SECURITY_ALERT
    assert result.run_id == manifest.run_id
    assert result.reason_codes == ("EXACT_SIGNED_RUN_CONTEXT_MATCH",)


@pytest.mark.parametrize(
    ("event_updates", "reason"),
    [
        ({"tenant_id": "tenant-b"}, "TENANT_MISMATCH"),
        ({"egress_identity": "unknown-egress"}, "EGRESS_IDENTITY_MISMATCH"),
        ({"telemetry_class": "exploit_attempt"}, "UNEXPECTED_TELEMETRY_CLASS"),
    ],
)
def test_event_mismatch_stays_security_incident(event_updates, reason) -> None:
    manifest = _manifest()
    result = _correlate_one(manifest, _event(manifest, **event_updates))

    assert result.disposition == AssessmentDisposition.SECURITY_INCIDENT
    assert result.run_id is None
    assert reason in result.reason_codes


def test_claimed_run_id_alone_cannot_authorize_out_of_scope_target() -> None:
    manifest = _manifest()
    result = _correlator([manifest], target_allowed=False).correlate_event(
        _event(manifest),
        revocation_epochs_by_grant={manifest.grant_id: 7},
    )

    assert result.disposition == AssessmentDisposition.SECURITY_INCIDENT
    assert "TARGET_OUT_OF_SCOPE" in result.reason_codes


def test_tampered_manifest_stays_security_incident() -> None:
    manifest = _manifest()
    tampered = manifest.model_copy(update={"max_correlated_events": 1_000})

    result = _correlate_one(tampered, _event(manifest))

    assert result.disposition == AssessmentDisposition.SECURITY_INCIDENT
    assert "INVALID_MANIFEST_SIGNATURE" in result.reason_codes


def test_wrong_key_id_stays_security_incident() -> None:
    manifest = _manifest().model_copy(update={"key_id": "unexpected-key"})

    result = _correlate_one(manifest, _event(manifest))

    assert result.disposition == AssessmentDisposition.SECURITY_INCIDENT
    assert "INVALID_MANIFEST_SIGNATURE" in result.reason_codes


def test_stale_revocation_epoch_stays_security_incident() -> None:
    manifest = _manifest()
    result = _correlate_one(
        manifest,
        _event(manifest),
        current_revocation_epoch=8,
    )

    assert result.disposition == AssessmentDisposition.SECURITY_INCIDENT
    assert "STALE_REVOCATION_EPOCH" in result.reason_codes


def test_scope_matcher_failure_stays_security_incident() -> None:
    manifest = _manifest()
    correlator = AssessmentCorrelator(
        AssessmentManifestSigner(SIGNING_KEY, key_id=KEY_ID),
        lambda _digest, _target: (_ for _ in ()).throw(RuntimeError("down")),
        lambda _event: [manifest],
    )

    result = correlator.correlate_event(
        _event(manifest),
        revocation_epochs_by_grant={manifest.grant_id: 7},
    )

    assert result.disposition == AssessmentDisposition.SECURITY_INCIDENT
    assert "SCOPE_MATCHER_ERROR" in result.reason_codes


def test_multiple_matching_manifests_are_ambiguous_incident() -> None:
    first = _manifest()
    second = _manifest(
        starts_at=first.starts_at,
        ends_at=first.ends_at,
    )
    event = _event(first, claimed_run_id=None)

    result = _correlator([first, second]).correlate_event(
        event,
        revocation_epochs_by_grant={"grant-a": 7},
    )

    assert result.disposition == AssessmentDisposition.SECURITY_INCIDENT
    assert result.reason_codes == ("AMBIGUOUS_SIGNED_RUN_MATCH",)


def test_candidate_set_requires_one_exact_match() -> None:
    manifest = _manifest()
    result = _correlator([manifest]).correlate_event(
        _event(manifest),
        revocation_epochs_by_grant={manifest.grant_id: 7},
    )

    assert result.disposition == AssessmentDisposition.ASSESSMENT_CONTEXT_MATCH


def test_late_event_stays_security_incident() -> None:
    manifest = _manifest(max_event_lateness_seconds=10)
    event = _event(
        manifest,
        observed_at=manifest.ends_at - timedelta(seconds=1),
        received_at=manifest.ends_at + timedelta(seconds=11),
    )

    result = _correlate_one(manifest, event)

    assert result.disposition == AssessmentDisposition.SECURITY_INCIDENT


def test_run_window_is_half_open() -> None:
    manifest = _manifest()
    event = _event(
        manifest,
        observed_at=manifest.ends_at,
        received_at=manifest.ends_at,
    )

    result = _correlate_one(manifest, event)

    assert result.disposition == AssessmentDisposition.SECURITY_INCIDENT


def test_manifest_requires_timezone_and_positive_window() -> None:
    with pytest.raises(ValidationError):
        _manifest(starts_at=datetime(2026, 7, 16, 10, 0))

    moment = datetime(2026, 7, 16, 10, 0, tzinfo=UTC)
    with pytest.raises(ValidationError):
        _manifest(starts_at=moment, ends_at=moment)
