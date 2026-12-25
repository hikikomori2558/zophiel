from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, ClassVar

from scraper_orchestration.core.contracts import DataSensitivity, ScrapeTask
from scraper_orchestration.storage.artifacts import ArtifactPayload
from scraper_orchestration.worker.tool_base import ToolInvocationWorker, ToolOutputError


@dataclass(frozen=True)
class WorkdirArtifact:
    """Разрешённый файл, созданный внутри рабочей директории текущей задачи."""

    kind: str
    relative_path: str
    content_type: str = "application/octet-stream"
    sensitivity: DataSensitivity = DataSensitivity.INTERNAL
    required: bool = True


class HeavyToolInvocationWorker(ToolInvocationWorker):
    """Расширение bounded subprocess runner с поддержкой артефактов.

    Я намеренно не реализую ещё один process runner. Subclasses только
    описывают файлы, которые должен создать проверенный CLI. Я читаю и сохраняю
    их до того, как ``ToolInvocationWorker`` удалит временную директорию.
    """

    success_artifacts_required: ClassVar[bool] = True
    max_success_artifact_count: ClassVar[int] = 100
    max_success_artifact_bytes: ClassVar[int] = 5_000_000
    max_success_artifacts_total_bytes: ClassVar[int] = 50_000_000

    def success_artifact_candidates(
        self,
        task: ScrapeTask,
        data: dict[str, Any],
    ) -> list[WorkdirArtifact]:
        return []

    async def collect_success_artifacts(
        self,
        task: ScrapeTask,
        data: dict[str, Any],
        stdout: bytes,
        stderr: bytes,
    ) -> list[ArtifactPayload]:
        candidates = self.success_artifact_candidates(task, data)
        if len(candidates) > self.max_success_artifact_count:
            raise ToolOutputError(
                f"tool declared {len(candidates)} artifacts; limit is "
                f"{self.max_success_artifact_count}"
            )

        root = self.task_workdir().resolve()
        total_bytes = 0
        payloads: list[ArtifactPayload] = []
        seen: set[Path] = set()
        for candidate in candidates:
            relative = PurePosixPath(candidate.relative_path)
            if relative.is_absolute() or ".." in relative.parts or not relative.parts:
                raise ToolOutputError(
                    f"unsafe success artifact path: {candidate.relative_path!r}"
                )
            path = root.joinpath(*relative.parts)
            if not path.exists():
                if candidate.required:
                    raise ToolOutputError(
                        f"required success artifact is missing: {candidate.relative_path}"
                    )
                continue
            if path.is_symlink() or not path.is_file():
                raise ToolOutputError(
                    f"success artifact must be a regular non-symlink file: "
                    f"{candidate.relative_path}"
                )
            resolved = path.resolve()
            if root not in resolved.parents or resolved in seen:
                raise ToolOutputError(
                    f"success artifact escapes or duplicates task workdir: "
                    f"{candidate.relative_path}"
                )
            seen.add(resolved)
            size = path.stat().st_size
            if size > self.max_success_artifact_bytes:
                raise ToolOutputError(
                    f"success artifact {candidate.relative_path!r} is {size} bytes; "
                    f"per-file limit is {self.max_success_artifact_bytes}"
                )
            total_bytes += size
            if total_bytes > self.max_success_artifacts_total_bytes:
                raise ToolOutputError(
                    f"success artifacts exceed total limit of "
                    f"{self.max_success_artifacts_total_bytes} bytes"
                )
            content = await asyncio.to_thread(path.read_bytes)
            extension = path.suffix.lstrip(".") or "bin"
            payloads.append(
                ArtifactPayload(
                    kind=candidate.kind,
                    content=content,
                    content_type=candidate.content_type,
                    extension=extension,
                    sensitivity=candidate.sensitivity,
                )
            )
        return payloads
