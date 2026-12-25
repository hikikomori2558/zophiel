from __future__ import annotations

import asyncio
import functools
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

import boto3

from scraper_orchestration.core.contracts import (
    ArtifactRef,
    DataSensitivity,
    ScrapeTask,
)

UTC = timezone.utc


@dataclass(frozen=True)
class ArtifactPayload:
    kind: str
    content: bytes | str
    content_type: str = "application/octet-stream"
    extension: str = "bin"
    sensitivity: DataSensitivity = DataSensitivity.INTERNAL
    original_size_bytes: int | None = None
    truncated: bool = False


class ArtifactSizeLimitError(ValueError):
    pass


class ArtifactStoreBackend(Protocol):
    async def capture_success(
        self,
        *,
        task: ScrapeTask,
        artifacts: list[ArtifactPayload],
    ) -> list[ArtifactRef]:
        """Сохраняю успешные артефакты получения данных до очистки задачи."""
        ...

    async def capture_failure(
        self,
        *,
        task: ScrapeTask,
        worker_id: str,
        error_type: str,
        error_message: str,
        artifacts: list[ArtifactPayload],
    ) -> list[ArtifactRef]:
        ...


_SENSITIVE_KEY_PARTS = (
    "api_key",
    "authorization",
    "cookie",
    "credential",
    "password",
    "proxy_url",
    "secret",
    "session",
    "token",
)
_MAX_FAILURE_REPORT_BYTES = 256_000
_MAX_FAILURE_ERROR_CHARS = 16_000


def _redact_sensitive(value: Any, *, key: str = "") -> Any:
    lowered = key.lower().replace("-", "_")
    if any(part in lowered for part in _SENSITIVE_KEY_PARTS):
        return "[REDACTED]"
    if isinstance(value, dict):
        return {
            str(child_key): _redact_sensitive(child_value, key=str(child_key))
            for child_key, child_value in value.items()
        }
    if isinstance(value, list):
        return [_redact_sensitive(item) for item in value]
    return value


def _redact_error_message(task: ScrapeTask, message: str) -> str:
    redacted = message

    def visit(value: Any, *, key: str = "") -> None:
        nonlocal redacted
        lowered = key.lower().replace("-", "_")
        if any(part in lowered for part in _SENSITIVE_KEY_PARTS):
            if isinstance(value, str) and value:
                redacted = redacted.replace(value, "[REDACTED]")
            return
        if isinstance(value, dict):
            for child_key, child_value in value.items():
                visit(child_value, key=str(child_key))
        elif isinstance(value, list):
            for child_value in value:
                visit(child_value, key=key)

    visit(task.payload)
    visit(task.headers)
    return redacted


def _failure_report_payload(
    *,
    task: ScrapeTask,
    worker_id: str,
    error_type: str,
    error_message: str,
    created_at: datetime,
) -> ArtifactPayload:
    redacted_task = _redact_sensitive(task.model_dump(mode="json"))
    report: dict[str, Any] = {
        "task": redacted_task,
        "worker_id": worker_id,
        "error_type": error_type,
        "error_message": _redact_error_message(task, error_message),
        "created_at": created_at.isoformat(),
    }
    serialized = json.dumps(
        report,
        ensure_ascii=False,
        default=str,
        indent=2,
    )
    original_size = len(serialized.encode("utf-8"))
    truncated = original_size > _MAX_FAILURE_REPORT_BYTES
    if truncated:
        # Я сохраняю диагностический JSON пригодным для разбора и не даю безграничной
        # полезной нагрузке задачи или строке ошибки обойти лимиты артефактов.
        task_summary = {
            key: redacted_task.get(key)
            for key in (
                "schema_version",
                "task_id",
                "target_url",
                "parser_type",
                "tenant_id",
                "project_id",
                "campaign_id",
                "domain",
                "correlation_id",
                "priority",
                "attempt",
                "max_attempts",
                "deadline_at",
                "dedupe_key",
                "proxy_mode",
                "proxy_session_id",
                "created_at",
            )
        }
        for key, value in task_summary.items():
            if isinstance(value, str) and len(value) > 2_048:
                task_summary[key] = value[:2_048] + "...[TRUNCATED]"
        task_summary["headers"] = {
            "_omitted": "failure report size limit",
            "key_count": len(task.headers),
        }
        task_summary["payload"] = {
            "_omitted": "failure report size limit",
            "key_count": len(task.payload),
        }
        report = {
            "task": task_summary,
            "worker_id": worker_id[:1_024],
            "error_type": error_type[:1_024],
            "error_message": _redact_error_message(task, error_message)[
                :_MAX_FAILURE_ERROR_CHARS
            ],
            "created_at": created_at.isoformat(),
            "report_truncated": True,
            "original_size_bytes": original_size,
        }
        serialized = json.dumps(
            report,
            ensure_ascii=False,
            default=str,
            indent=2,
        )
        if len(serialized.encode("utf-8")) > _MAX_FAILURE_REPORT_BYTES:
            raise ValueError("bounded failure report unexpectedly exceeds its hard limit")
    return ArtifactPayload(
        kind="failure_report",
        content=serialized,
        content_type="application/json",
        extension="json",
        sensitivity=DataSensitivity.RESTRICTED,
        original_size_bytes=original_size,
        truncated=truncated,
    )


def _payload_bytes(
    payload: ArtifactPayload,
    max_bytes: int,
    *,
    allow_truncate: bool,
) -> tuple[bytes, bool, int]:
    content = (
        payload.content.encode("utf-8")
        if isinstance(payload.content, str)
        else payload.content
    )
    actual_size = len(content)
    original_size = max(actual_size, payload.original_size_bytes or 0)
    size_truncated = actual_size > max_bytes
    if size_truncated and not allow_truncate:
        raise ArtifactSizeLimitError(
            f"artifact {payload.kind!r} is {original_size} bytes; limit is {max_bytes}"
        )
    return content[:max_bytes], payload.truncated or size_truncated, original_size


class LocalArtifactStore:
    def __init__(
        self,
        *,
        root_path: str,
        max_bytes_per_artifact: int = 5_000_000,
    ) -> None:
        self.root_path = Path(root_path).expanduser().resolve()
        self.max_bytes_per_artifact = max_bytes_per_artifact

    async def capture_success(
        self,
        *,
        task: ScrapeTask,
        artifacts: list[ArtifactPayload],
    ) -> list[ArtifactRef]:
        return await asyncio.to_thread(self._capture_success_sync, task, artifacts)

    def _capture_success_sync(
        self,
        task: ScrapeTask,
        artifacts: list[ArtifactPayload],
    ) -> list[ArtifactRef]:
        created_at = datetime.now(UTC)
        artifact_dir = self._artifact_dir(task, created_at, "success")
        artifact_dir.mkdir(parents=True, exist_ok=True)
        return [
            self._write_payload(
                artifact_dir=artifact_dir,
                payload=payload,
                index=index,
                created_at=created_at,
                allow_truncate=False,
            )
            for index, payload in enumerate(artifacts)
        ]

    async def capture_failure(
        self,
        *,
        task: ScrapeTask,
        worker_id: str,
        error_type: str,
        error_message: str,
        artifacts: list[ArtifactPayload],
    ) -> list[ArtifactRef]:
        return await asyncio.to_thread(
            self._capture_failure_sync,
            task,
            worker_id,
            error_type,
            error_message,
            artifacts,
        )

    def _capture_failure_sync(
        self,
        task: ScrapeTask,
        worker_id: str,
        error_type: str,
        error_message: str,
        artifacts: list[ArtifactPayload],
    ) -> list[ArtifactRef]:
        created_at = datetime.now(UTC)
        failure_dir = self._artifact_dir(task, created_at, "failure")
        failure_dir.mkdir(parents=True, exist_ok=True)
        refs: list[ArtifactRef] = [
            self._write_failure_report(
                artifact_dir=failure_dir,
                task=task,
                worker_id=worker_id,
                error_type=error_type,
                error_message=error_message,
                created_at=created_at,
            ),
        ]
        for index, payload in enumerate(artifacts, start=1):
            refs.append(
                self._write_payload(
                    artifact_dir=failure_dir,
                    payload=payload,
                    index=index,
                    created_at=created_at,
                    allow_truncate=True,
                )
            )
        return refs

    def _write_payload(
        self,
        *,
        artifact_dir: Path,
        payload: ArtifactPayload,
        index: int,
        created_at: datetime,
        skip_size_limit: bool = False,
        allow_truncate: bool = False,
    ) -> ArtifactRef:
        limit = (
            len(payload.content)
            if skip_size_limit and isinstance(payload.content, bytes)
            else None
        )
        if skip_size_limit and isinstance(payload.content, str):
            limit = len(payload.content.encode("utf-8"))
        content, truncated, original_size = _payload_bytes(
            payload,
            limit if limit is not None else self.max_bytes_per_artifact,
            allow_truncate=allow_truncate,
        )
        extension = self._safe_segment(payload.extension.lstrip(".") or "bin")
        filename = f"{index:02d}-{self._safe_segment(payload.kind)}.{extension}"
        path = artifact_dir / filename
        path.write_bytes(content)
        return ArtifactRef(
            kind=payload.kind,
            uri=path.as_uri(),
            content_type=payload.content_type,
            size_bytes=len(content),
            original_size_bytes=original_size,
            sha256=hashlib.sha256(content).hexdigest(),
            truncated=truncated,
            sensitivity=payload.sensitivity,
            created_at=created_at,
        )

    def _write_failure_report(
        self,
        *,
        artifact_dir: Path,
        task: ScrapeTask,
        worker_id: str,
        error_type: str,
        error_message: str,
        created_at: datetime,
    ) -> ArtifactRef:
        report_payload = _failure_report_payload(
            task=task,
            worker_id=worker_id,
            error_type=error_type,
            error_message=error_message,
            created_at=created_at,
        )
        return self._write_payload(
            artifact_dir=artifact_dir,
            payload=report_payload,
            index=0,
            created_at=created_at,
            skip_size_limit=True,
            allow_truncate=False,
        )

    def _artifact_dir(self, task: ScrapeTask, created_at: datetime, outcome: str) -> Path:
        day = created_at.strftime("%Y-%m-%d")
        return (
            self.root_path
            / self._safe_segment(task.tenant_id)
            / self._safe_segment(task.parser_type)
            / day
            / self._safe_segment(task.task_id)
            / self._safe_segment(outcome)
        )

    @staticmethod
    def _safe_segment(value: str) -> str:
        safe = "".join(
            char if char.isalnum() or char in {"-", "_", "."} else "_"
            for char in value
        )
        return safe[:160] or "unknown"


class S3ArtifactStore:
    """S3-compatible хранилище артефактов: MinIO, AWS S3 и аналоги."""

    def __init__(
        self,
        *,
        bucket: str,
        endpoint_url: str | None = None,
        region_name: str | None = None,
        access_key_id: str | None = None,
        secret_access_key: str | None = None,
        server_side_encryption: str | None = None,
        sse_kms_key_id: str | None = None,
        prefix: str = "scraper-artifacts",
        max_bytes_per_artifact: int = 5_000_000,
    ) -> None:
        self.bucket = bucket
        self.prefix = prefix.strip("/")
        self.max_bytes_per_artifact = max_bytes_per_artifact
        self.server_side_encryption = server_side_encryption
        self.sse_kms_key_id = sse_kms_key_id
        session_kwargs: dict[str, str] = {}
        if access_key_id:
            session_kwargs["aws_access_key_id"] = access_key_id
        if secret_access_key:
            session_kwargs["aws_secret_access_key"] = secret_access_key
        client_kwargs: dict[str, str] = {}
        if endpoint_url:
            client_kwargs["endpoint_url"] = endpoint_url
        if region_name:
            client_kwargs["region_name"] = region_name
        session = boto3.Session(**session_kwargs) if session_kwargs else boto3.Session()
        self._client = session.client("s3", **client_kwargs)

    async def capture_success(
        self,
        *,
        task: ScrapeTask,
        artifacts: list[ArtifactPayload],
    ) -> list[ArtifactRef]:
        created_at = datetime.now(UTC)
        refs: list[ArtifactRef] = []
        for index, payload in enumerate(artifacts):
            refs.append(
                await self._write_payload(
                    task=task,
                    payload=payload,
                    index=index,
                    created_at=created_at,
                    outcome="success",
                    allow_truncate=False,
                )
            )
        return refs

    async def capture_failure(
        self,
        *,
        task: ScrapeTask,
        worker_id: str,
        error_type: str,
        error_message: str,
        artifacts: list[ArtifactPayload],
    ) -> list[ArtifactRef]:
        created_at = datetime.now(UTC)
        report_payload = _failure_report_payload(
            task=task,
            worker_id=worker_id,
            error_type=error_type,
            error_message=error_message,
            created_at=created_at,
        )
        payloads = [report_payload, *artifacts]
        refs: list[ArtifactRef] = []
        for index, payload in enumerate(payloads):
            refs.append(
                await self._write_payload(
                    task=task,
                    payload=payload,
                    index=index,
                    created_at=created_at,
                    outcome="failure",
                    allow_truncate=True,
                    skip_size_limit=index == 0,
                )
            )
        return refs

    async def _write_payload(
        self,
        *,
        task: ScrapeTask,
        payload: ArtifactPayload,
        index: int,
        created_at: datetime,
        outcome: str,
        allow_truncate: bool,
        skip_size_limit: bool = False,
    ) -> ArtifactRef:
        content_size = (
            len(payload.content.encode("utf-8"))
            if isinstance(payload.content, str)
            else len(payload.content)
        )
        content, truncated, original_size = _payload_bytes(
            payload,
            content_size if skip_size_limit else self.max_bytes_per_artifact,
            allow_truncate=allow_truncate,
        )
        day = created_at.strftime("%Y-%m-%d")
        extension = self._safe_segment(payload.extension.lstrip(".") or "bin")
        key = (
            f"{self.prefix}/{self._safe_segment(task.tenant_id)}/"
            f"{self._safe_segment(task.parser_type)}/{day}/"
            f"{self._safe_segment(task.task_id)}/{self._safe_segment(outcome)}/"
            f"{index:02d}-{self._safe_segment(payload.kind)}.{extension}"
        )
        put_kwargs: dict[str, Any] = {
            "Bucket": self.bucket,
            "Key": key,
            "Body": content,
            "ContentType": payload.content_type,
        }
        if self.server_side_encryption:
            put_kwargs["ServerSideEncryption"] = self.server_side_encryption
        if self.sse_kms_key_id:
            put_kwargs["SSEKMSKeyId"] = self.sse_kms_key_id
        put = functools.partial(self._client.put_object, **put_kwargs)
        await asyncio.to_thread(put)
        return ArtifactRef(
            kind=payload.kind,
            uri=f"s3://{self.bucket}/{key}",
            content_type=payload.content_type,
            size_bytes=len(content),
            original_size_bytes=original_size,
            sha256=hashlib.sha256(content).hexdigest(),
            truncated=truncated,
            sensitivity=payload.sensitivity,
            created_at=created_at,
        )

    @staticmethod
    def _safe_segment(value: str) -> str:
        safe = "".join(
            char if char.isalnum() or char in {"-", "_", "."} else "_"
            for char in value
        )
        return safe[:160] or "unknown"
