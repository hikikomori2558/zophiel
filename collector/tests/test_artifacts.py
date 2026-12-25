from __future__ import annotations

import asyncio
import json
from unittest.mock import patch

import pytest

from scraper_orchestration.core.contracts import ScrapeTask
from scraper_orchestration.core.contracts import DataSensitivity
from scraper_orchestration.storage.artifacts import (
    ArtifactPayload,
    LocalArtifactStore,
    S3ArtifactStore,
)


@pytest.mark.asyncio
async def test_local_artifact_store_writes_failure_report_and_payload(tmp_path) -> None:
    task = ScrapeTask(target_url="https://example.com/a", parser_type="company_profile")
    store = LocalArtifactStore(root_path=str(tmp_path), max_bytes_per_artifact=20)

    refs = await store.capture_failure(
        task=task,
        worker_id="worker-1",
        error_type="SessionDisconnectedError",
        error_message="lost",
        artifacts=[
            ArtifactPayload(
                kind="html",
                content="<html>abcdefghijklmnopqrstuvwxyz</html>",
                content_type="text/html",
                extension="html",
            )
        ],
    )

    assert [ref.kind for ref in refs] == ["failure_report", "html"]
    assert refs[0].sensitivity is DataSensitivity.RESTRICTED
    assert refs[1].size_bytes == 20
    report_path = tmp_path / task.tenant_id / task.parser_type
    report_files = list(report_path.glob("**/00-failure_report.json"))
    assert report_files
    assert json.loads(report_files[0].read_text())["worker_id"] == "worker-1"


@pytest.mark.asyncio
async def test_failure_report_stays_bounded_and_valid_json(tmp_path) -> None:
    task = ScrapeTask(
        target_url="https://example.com/a",
        parser_type="company_profile",
        payload={"notes": "x" * 300_000, "api_token": "must-not-leak"},
    )
    store = LocalArtifactStore(root_path=str(tmp_path), max_bytes_per_artifact=20)

    refs = await store.capture_failure(
        task=task,
        worker_id="worker-1",
        error_type="TestError",
        error_message="failed with must-not-leak",
        artifacts=[],
    )

    report_path = next(tmp_path.glob("**/00-failure_report.json"))
    report_bytes = report_path.read_bytes()
    report = json.loads(report_bytes)
    assert len(report_bytes) <= 256_000
    assert report["report_truncated"] is True
    assert report["task"]["payload"]["_omitted"] == "failure report size limit"
    assert "must-not-leak" not in report_path.read_text()
    assert refs[0].truncated is True
    assert refs[0].original_size_bytes > refs[0].size_bytes


@pytest.mark.asyncio
async def test_s3_write_does_not_block_event_loop() -> None:
    """Запись boto3 должна выполняться через asyncio.to_thread."""
    store = S3ArtifactStore(
        bucket="test-bucket",
        endpoint_url="http://localhost:9000",
        region_name="us-east-1",
        access_key_id="fake",
        secret_access_key="fake",
    )
    task = ScrapeTask(target_url="https://example.com/a", parser_type="company_profile")

    with patch.object(store._client, "put_object") as mock_put:
        with patch("asyncio.to_thread", wraps=asyncio.to_thread) as mock_to_thread:
            await store.capture_failure(
                task=task,
                worker_id="w-1",
                error_type="TestError",
                error_message="test",
                artifacts=[],
            )
            assert mock_to_thread.called
            assert mock_put.called
