from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from scraper_orchestration.core.contracts import (
    ArtifactRef,
    DataSensitivity,
    NormalizationState,
    RawObservationEnvelope,
    ScrapedRecord,
)
from scraper_orchestration.transport.redis_queue import RedisOutputQueue


UTC = timezone.utc


def _artifact() -> ArtifactRef:
    return ArtifactRef(
        kind="source_jsonl",
        uri="s3://tenant-artifacts/run/source.jsonl",
        content_type="application/x-ndjson",
        size_bytes=17,
        original_size_bytes=17,
        sha256="a" * 64,
        sensitivity=DataSensitivity.RESTRICTED,
        created_at=datetime(2026, 7, 14, 12, 0, tzinfo=UTC),
    )


def _record() -> ScrapedRecord:
    return ScrapedRecord(
        task_id="task-1",
        parser_type="native_jsonl",
        tenant_id="tenant-a",
        project_id="project-a",
        campaign_id="campaign-a",
        authorization_scope=f"v1-{'b' * 64}",
        correlation_id="correlation-1",
        source_url="https://example.test/source",
        scraped_at=datetime(2026, 7, 14, 12, 30, tzinfo=UTC),
        data={"native_field": "UNCHANGED", "rows": [{"Host": "EXAMPLE.TEST"}]},
        source_media_type="application/x-ndjson",
        source_schema="native-jsonl-v2",
        tool_revision="revision-abc",
        sensitivity=DataSensitivity.RESTRICTED,
        retention_until=datetime(2026, 10, 12, 12, 30, tzinfo=UTC),
        artifacts=[_artifact()],
        acquisition_parameters={"sites": ["source-native-site"]},
        metadata={
            "transport_transforms": ["jsonl_decode"],
        },
    )


def test_raw_observation_hash_is_deterministic_and_excludes_execution_scope() -> None:
    artifact = _artifact()
    common = {
        "parser_type": "native_jsonl",
        "source_url": "https://example.test/source",
        "raw_data": {"z": 2, "a": 1},
        "source_media_type": "application/x-ndjson",
        "source_schema": "native-jsonl-v2",
        "tool_revision": "revision-abc",
        "acquisition_parameters": {"query_mode": "complete"},
        "artifacts": [artifact],
    }
    first = RawObservationEnvelope(
        task_id="task-1",
        tenant_id="tenant-a",
        project_id="project-a",
        campaign_id="campaign-a",
        correlation_id="correlation-a",
        observed_at=datetime(2026, 7, 14, 12, 0, tzinfo=UTC),
        provenance={"worker": "worker-a"},
        sensitivity=DataSensitivity.INTERNAL,
        **common,
    )
    second = RawObservationEnvelope(
        task_id="task-2",
        tenant_id="tenant-b",
        project_id="project-b",
        campaign_id="campaign-b",
        correlation_id="correlation-b",
        observed_at=datetime(2026, 7, 15, 12, 0, tzinfo=UTC),
        provenance={"worker": "worker-b"},
        sensitivity=DataSensitivity.RESTRICTED,
        **common,
    )

    identity_payload = {
        "parser_type": common["parser_type"],
        "source_url": common["source_url"],
        "raw_data": common["raw_data"],
        "acquisition_parameters": common["acquisition_parameters"],
        "source_media_type": common["source_media_type"],
        "source_schema": common["source_schema"],
        "tool_revision": common["tool_revision"],
        "artifacts": [
            {
                "kind": artifact.kind,
                "content_type": artifact.content_type,
                "sha256": artifact.sha256,
                "size_bytes": artifact.size_bytes,
                "original_size_bytes": artifact.original_size_bytes,
                "truncated": artifact.truncated,
            }
        ],
    }
    expected_hash = hashlib.sha256(
        json.dumps(
            identity_payload,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()

    assert first.content_hash == expected_hash
    assert second.content_hash == expected_hash
    assert first.observation_id == f"sha256:{expected_hash}"
    assert second.observation_id == first.observation_id
    assert first.tenant_id == "tenant-a"
    assert second.tenant_id == "tenant-b"
    assert first.provenance == {"worker": "worker-a"}
    assert second.provenance == {"worker": "worker-b"}
    assert first.sensitivity is DataSensitivity.INTERNAL
    assert second.sensitivity is DataSensitivity.RESTRICTED


def test_scraped_record_projects_tenant_provenance_and_sensitivity_without_normalizing() -> None:
    record = _record()

    observation = record.to_raw_observation()

    assert observation.task_id == record.task_id
    assert observation.tenant_id == "tenant-a"
    assert observation.project_id == "project-a"
    assert observation.campaign_id == "campaign-a"
    assert observation.correlation_id == "correlation-1"
    assert observation.raw_data == record.data
    assert observation.raw_data["rows"][0]["Host"] == "EXAMPLE.TEST"
    assert observation.normalization_state is NormalizationState.RAW
    assert observation.sensitivity is DataSensitivity.RESTRICTED
    assert observation.authorization_scope == f"v1-{'b' * 64}"
    assert observation.retention_until == record.retention_until
    assert observation.acquisition_parameters == record.acquisition_parameters
    assert observation.provenance == record.metadata
    assert observation.artifacts == record.artifacts
    assert observation.tool_revision == "revision-abc"


def test_stream_fields_atomically_carry_legacy_payload_and_raw_observation() -> None:
    record = _record()
    payload = RedisOutputQueue._json_payload(record)

    fields = RedisOutputQueue._stream_fields(record, payload)

    assert set(fields) == {"payload", "observation"}
    assert "data" not in fields
    assert fields["payload"] == payload
    assert ScrapedRecord.model_validate_json(fields["payload"]) == record

    observation = RawObservationEnvelope.model_validate_json(fields["observation"])
    assert observation.task_id == record.task_id
    assert observation.tenant_id == record.tenant_id
    assert observation.raw_data == record.data
    assert observation.sensitivity is DataSensitivity.RESTRICTED
    assert observation.authorization_scope == record.authorization_scope
    assert "authorization_scope" not in observation.provenance


@pytest.mark.parametrize(
    "raw_data",
    [
        {"value": float("nan")},
        {"value": float("inf")},
        {"value": datetime(2026, 7, 14, tzinfo=UTC)},
        {"value": {"unordered"}},
    ],
)
def test_raw_observation_rejects_non_json_values(raw_data: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        RawObservationEnvelope(
            task_id="task-1",
            parser_type="native_jsonl",
            source_url="https://example.test/source",
            raw_data=raw_data,
        )


def test_raw_observation_round_trip_preserves_its_content_hash() -> None:
    observation = _record().to_raw_observation()

    round_tripped = RawObservationEnvelope.model_validate_json(
        observation.model_dump_json()
    )

    assert round_tripped == observation
    assert round_tripped.content_hash == observation.content_hash


@pytest.mark.parametrize("model", [ScrapedRecord, RawObservationEnvelope])
def test_result_contracts_reject_unknown_schema_version(model: type) -> None:
    field = "data" if model is ScrapedRecord else "raw_data"
    with pytest.raises(ValidationError):
        model(
            schema_version=2,
            task_id="task-1",
            parser_type="native_jsonl",
            source_url="https://example.test/source",
            **{field: {}},
        )
