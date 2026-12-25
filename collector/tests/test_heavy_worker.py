from __future__ import annotations

import hashlib
import json
import sys
import textwrap
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import pytest

from scraper_orchestration.core.contracts import (
    DataSensitivity,
    ScrapedRecord,
    ScrapeTask,
)
from scraper_orchestration.storage.artifacts import LocalArtifactStore
from scraper_orchestration.worker.heavy import HeavyToolInvocationWorker, WorkdirArtifact
from scraper_orchestration.worker.tool_base import ToolOutputError


class _FixtureHeavyWorker(HeavyToolInvocationWorker):
    binary_path = sys.executable
    source_media_type = "application/json"
    source_schema = "fixture-native-v1"
    tool_revision = "fixture-revision"
    result_sensitivity = DataSensitivity.RESTRICTED

    def __init__(
        self,
        *args,
        candidates: list[WorkdirArtifact],
        fixture_workdir: Path | None = None,
        **kwargs,
    ) -> None:
        self._candidates = candidates
        self._fixture_workdir = fixture_workdir
        super().__init__(*args, **kwargs)

    def build_command(self, task: ScrapeTask) -> list[str]:
        return [self._binary_path, str(task.payload["script"])]

    def parse_output(
        self,
        task: ScrapeTask,
        stdout: bytes,
        stderr: bytes,
    ) -> dict[str, Any]:
        return json.loads(stdout.decode("utf-8")) if stdout.strip() else {}

    def success_artifact_candidates(
        self,
        task: ScrapeTask,
        data: dict[str, Any],
    ) -> list[WorkdirArtifact]:
        return self._candidates

    def task_workdir(self) -> Path:
        if self._fixture_workdir is not None:
            return self._fixture_workdir
        return super().task_workdir()


def _task(*, script: Path | None = None) -> ScrapeTask:
    payload: dict[str, Any] = {}
    if script is not None:
        payload["script"] = str(script)
    return ScrapeTask(
        task_id="heavy-task",
        target_url="https://example.test/",
        parser_type="heavy_fixture",
        tenant_id="tenant-a",
        payload=payload,
    )


def _worker(
    *,
    candidates: list[WorkdirArtifact],
    fixture_workdir: Path | None = None,
    artifact_store: LocalArtifactStore | None = None,
) -> _FixtureHeavyWorker:
    return _FixtureHeavyWorker(
        "heavy_fixture",
        object(),  # type: ignore[arg-type]
        result_model=ScrapedRecord,
        max_retries=0,
        candidates=candidates,
        fixture_workdir=fixture_workdir,
        artifact_store=artifact_store,
    )


async def _collect(worker: _FixtureHeavyWorker):
    return await worker.collect_success_artifacts(_task(), {}, b"", b"")


@pytest.mark.asyncio
@pytest.mark.parametrize("unsafe_path", ["../escape.bin", "/tmp/escape.bin"])
async def test_heavy_worker_rejects_path_traversal_and_absolute_paths(
    tmp_path: Path,
    unsafe_path: str,
) -> None:
    worker = _worker(
        candidates=[WorkdirArtifact(kind="result", relative_path=unsafe_path)],
        fixture_workdir=tmp_path,
    )

    with pytest.raises(ToolOutputError, match="unsafe success artifact path"):
        await _collect(worker)


@pytest.mark.asyncio
async def test_heavy_worker_rejects_symlink_artifact(tmp_path: Path) -> None:
    target = tmp_path / "target.bin"
    target.write_bytes(b"evidence")
    link = tmp_path / "result.bin"
    try:
        link.symlink_to(target)
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f"symlinks are unavailable: {exc}")
    worker = _worker(
        candidates=[WorkdirArtifact(kind="result", relative_path=link.name)],
        fixture_workdir=tmp_path,
    )

    with pytest.raises(ToolOutputError, match="regular non-symlink file"):
        await _collect(worker)


@pytest.mark.asyncio
async def test_heavy_worker_enforces_artifact_count_bound(tmp_path: Path) -> None:
    worker = _worker(
        candidates=[
            WorkdirArtifact(kind="one", relative_path="one.bin"),
            WorkdirArtifact(kind="two", relative_path="two.bin"),
        ],
        fixture_workdir=tmp_path,
    )
    worker.max_success_artifact_count = 1

    with pytest.raises(ToolOutputError, match=r"declared 2 artifacts; limit is 1"):
        await _collect(worker)


@pytest.mark.asyncio
async def test_heavy_worker_enforces_per_file_bound(tmp_path: Path) -> None:
    (tmp_path / "large.bin").write_bytes(b"12345")
    worker = _worker(
        candidates=[WorkdirArtifact(kind="large", relative_path="large.bin")],
        fixture_workdir=tmp_path,
    )
    worker.max_success_artifact_bytes = 4

    with pytest.raises(ToolOutputError, match=r"per-file limit is 4"):
        await _collect(worker)


@pytest.mark.asyncio
async def test_heavy_worker_enforces_total_size_bound(tmp_path: Path) -> None:
    (tmp_path / "one.bin").write_bytes(b"1234")
    (tmp_path / "two.bin").write_bytes(b"5678")
    worker = _worker(
        candidates=[
            WorkdirArtifact(kind="one", relative_path="one.bin"),
            WorkdirArtifact(kind="two", relative_path="two.bin"),
        ],
        fixture_workdir=tmp_path,
    )
    worker.max_success_artifact_bytes = 10
    worker.max_success_artifacts_total_bytes = 7

    with pytest.raises(ToolOutputError, match=r"total limit of 7 bytes"):
        await _collect(worker)


@pytest.mark.asyncio
async def test_heavy_worker_persists_source_artifact_with_sha_and_manifest(
    tmp_path: Path,
) -> None:
    source_bytes = b"source-native-evidence"
    script = tmp_path / "produce_artifact.py"
    script.write_text(
        textwrap.dedent(
            f"""
            import json
            from pathlib import Path

            Path("result.bin").write_bytes({source_bytes!r})
            print(json.dumps({{"artifact": "result.bin", "native": "UNCHANGED"}}))
            """
        ),
        encoding="utf-8",
    )
    store = LocalArtifactStore(
        root_path=str(tmp_path / "stored"),
        max_bytes_per_artifact=1_000,
    )
    worker = _worker(
        candidates=[
            WorkdirArtifact(
                kind="source_result",
                relative_path="result.bin",
                content_type="application/octet-stream",
                sensitivity=DataSensitivity.RESTRICTED,
            )
        ],
        artifact_store=store,
    )

    result = await worker.scrape(_task(script=script))

    assert result.data == {"artifact": "result.bin", "native": "UNCHANGED"}
    assert result.source_schema == "fixture-native-v1"
    assert result.tool_revision == "fixture-revision"
    assert result.sensitivity is DataSensitivity.RESTRICTED
    assert len(result.artifacts) == 1
    ref = result.artifacts[0]
    assert ref.kind == "source_result"
    assert ref.size_bytes == len(source_bytes)
    assert ref.original_size_bytes == len(source_bytes)
    assert ref.sha256 == hashlib.sha256(source_bytes).hexdigest()
    assert ref.truncated is False
    assert ref.sensitivity is DataSensitivity.RESTRICTED

    stored_path = Path(unquote(urlsplit(ref.uri).path))
    assert stored_path.read_bytes() == source_bytes

    observation = result.to_raw_observation()
    assert observation.artifacts == result.artifacts
    assert observation.artifacts[0].sha256 == ref.sha256
    assert observation.raw_data["native"] == "UNCHANGED"
    assert observation.sensitivity is DataSensitivity.RESTRICTED

