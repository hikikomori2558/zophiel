from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pydantic import Field

from scraper_orchestration.core.contracts import (
    DataSensitivity,
    ScrapedRecord,
    ScrapeTask,
)
from scraper_orchestration.parsers.tool_utils import integer, proxy_url
from scraper_orchestration.worker.heavy import HeavyToolInvocationWorker, WorkdirArtifact
from scraper_orchestration.worker.tool_base import ToolInvocationWorker, ToolOutputError
from scraper_orchestration.worker.tool_base import strict_json_loads


def _proxy_environment(worker: ToolInvocationWorker, task: ScrapeTask) -> dict[str, str]:
    environment = ToolInvocationWorker.build_environment(worker, task)
    configured_proxy = proxy_url(task, schemes=frozenset({"http", "https"}))
    if configured_proxy:
        environment["HTTP_PROXY"] = configured_proxy
        environment["HTTPS_PROXY"] = configured_proxy
        environment["ALL_PROXY"] = configured_proxy
    return environment


class PhotonRecord(ScrapedRecord):
    data: dict[str, Any] = Field(description="Исходные export dataset-ы Photon.")


class PhotonWorker(HeavyToolInvocationWorker):
    binary_path = "python"
    binary_env_var = "PHOTON_PYTHON_PATH"
    timeout_seconds = 900.0
    network_path = "http_proxy"
    proxy_environment_variable = "TOOL_HTTP_PROXY_URL"
    proxy_required = True
    tool_revision = "7781cd676a33a9b35b31d2512ebb4264689e8b15"
    transport_transforms = ("json_file_decode", "tls_verification_enforcement")
    source_schema = "photon-exported-json/1"
    result_sensitivity = DataSensitivity.RESTRICTED
    acquisition_parameter_names = (
        "crawl_level",
        "threads",
        "delay_seconds",
        "request_timeout_seconds",
    )

    _DATASET_FILES = (
        "files.txt",
        "intel.txt",
        "robots.txt",
        "custom.txt",
        "failed.txt",
        "internal.txt",
        "scripts.txt",
        "external.txt",
        "fuzzable.txt",
        "endpoints.txt",
        "keys.txt",
    )

    def build_command(self, task: ScrapeTask) -> list[str]:
        output_dir = self.task_workdir() / "photon-output"
        return [
            self._binary_path,
            os.getenv("PHOTON_SCRIPT_PATH", "/opt/photon/photon.py"),
            "--url",
            str(task.target_url),
            "--export",
            "json",
            "--output",
            str(output_dir),
            "--level",
            str(integer(task, "crawl_level", default=2, minimum=1, maximum=3)),
            "--threads",
            str(integer(task, "threads", default=2, minimum=1, maximum=10)),
            "--delay",
            str(integer(task, "delay_seconds", default=0, minimum=0, maximum=10)),
            "--timeout",
            str(integer(task, "request_timeout_seconds", default=10, minimum=1, maximum=60)),
        ]

    def build_environment(self, task: ScrapeTask) -> dict[str, str]:
        return _proxy_environment(self, task)

    def parse_output(self, task: ScrapeTask, stdout: bytes, stderr: bytes) -> dict[str, Any]:
        report = self.task_workdir() / "photon-output" / "exported.json"
        if not report.is_file():
            raise ToolOutputError("Photon did not create photon-output/exported.json")
        if report.stat().st_size > self.max_success_artifact_bytes:
            raise ToolOutputError("Photon exported.json exceeds the configured artifact limit")
        document = strict_json_loads(report.read_text(encoding="utf-8"))
        if not isinstance(document, dict):
            raise ToolOutputError("Photon exported.json must contain one JSON object")
        return document

    def success_artifact_candidates(
        self,
        task: ScrapeTask,
        data: dict[str, Any],
    ) -> list[WorkdirArtifact]:
        candidates = [
            WorkdirArtifact(
                kind="photon_exported_json",
                relative_path="photon-output/exported.json",
                content_type="application/json",
                sensitivity=DataSensitivity.RESTRICTED,
            )
        ]
        candidates.extend(
            WorkdirArtifact(
                kind=f"photon_{Path(filename).stem}",
                relative_path=f"photon-output/{filename}",
                content_type="text/plain; charset=utf-8",
                sensitivity=DataSensitivity.RESTRICTED,
                required=False,
            )
            for filename in self._DATASET_FILES
        )
        return candidates


class GowitnessRecord(ScrapedRecord):
    data: dict[str, Any] = Field(description="Исходные JSONL-записи gowitness.")


class GowitnessWorker(HeavyToolInvocationWorker):
    binary_path = "gowitness"
    binary_env_var = "GOWITNESS_BINARY_PATH"
    timeout_seconds = 300.0
    network_path = "http_proxy"
    proxy_environment_variable = "TOOL_HTTP_PROXY_URL"
    proxy_required = True
    tool_revision = "4f562901bc2327b8e206fcd68a2767bd79a4634f"
    transport_transforms = ("jsonl_file_decode",)
    source_media_type = "application/x-ndjson"
    source_schema = "gowitness-jsonl/3.1.1"
    result_sensitivity = DataSensitivity.RESTRICTED
    acquisition_parameter_names = ("page_timeout_seconds", "delay_seconds")
    max_success_artifact_count = 10

    def build_command(self, task: ScrapeTask) -> list[str]:
        screenshot_dir = self.task_workdir() / "screenshots"
        report = self.task_workdir() / "gowitness.jsonl"
        command = [
            self._binary_path,
            "--quiet",
            "scan",
            "single",
            "--url",
            str(task.target_url),
            "--threads",
            "1",
            "--timeout",
            str(integer(task, "page_timeout_seconds", default=60, minimum=5, maximum=180)),
            "--delay",
            str(integer(task, "delay_seconds", default=2, minimum=0, maximum=20)),
            "--screenshot-path",
            str(screenshot_dir),
            "--write-jsonl",
            "--write-jsonl-file",
            str(report),
            "--skip-html",
            "--skip-network-logs",
        ]
        configured_proxy = proxy_url(task, schemes=frozenset({"http", "https"}))
        if configured_proxy:
            command.extend(("--chrome-proxy", configured_proxy))
        return command

    def build_environment(self, task: ScrapeTask) -> dict[str, str]:
        return _proxy_environment(self, task)

    def parse_output(self, task: ScrapeTask, stdout: bytes, stderr: bytes) -> dict[str, Any]:
        report = self.task_workdir() / "gowitness.jsonl"
        if not report.is_file():
            raise ToolOutputError("gowitness did not create gowitness.jsonl")
        if report.stat().st_size > self.max_success_artifact_bytes:
            raise ToolOutputError("gowitness JSONL exceeds the configured artifact limit")
        records: list[Any] = []
        for line_number, line in enumerate(report.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                records.append(strict_json_loads(line))
            except json.JSONDecodeError as exc:
                raise ToolOutputError(
                    f"invalid gowitness JSONL on line {line_number}: {exc.msg}"
                ) from exc
        return {"records": records}

    def success_artifact_candidates(
        self,
        task: ScrapeTask,
        data: dict[str, Any],
    ) -> list[WorkdirArtifact]:
        candidates = [
            WorkdirArtifact(
                kind="gowitness_jsonl",
                relative_path="gowitness.jsonl",
                content_type="application/x-ndjson",
                sensitivity=DataSensitivity.RESTRICTED,
            )
        ]
        screenshot_dir = self.task_workdir() / "screenshots"
        if screenshot_dir.is_dir():
            for index, path in enumerate(sorted(screenshot_dir.iterdir())):
                if path.suffix.lower() not in {".jpg", ".jpeg", ".png"}:
                    continue
                media_type = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
                candidates.append(
                    WorkdirArtifact(
                        kind=f"gowitness_screenshot_{index}",
                        relative_path=path.relative_to(self.task_workdir()).as_posix(),
                        content_type=media_type,
                        sensitivity=DataSensitivity.RESTRICTED,
                    )
                )
        return candidates


class TruffleHogRecord(ScrapedRecord):
    data: dict[str, Any] = Field(description="Очищенные исходные JSON-находки TruffleHog.")


class TruffleHogWorker(ToolInvocationWorker):
    binary_path = "trufflehog"
    binary_env_var = "TRUFFLEHOG_BINARY_PATH"
    timeout_seconds = 900.0
    network_path = "http_proxy"
    proxy_environment_variable = "TOOL_HTTP_PROXY_URL"
    proxy_required = True
    tool_revision = "547fc644180a2b4a281d23a9b01834d90ac17d11"
    transport_transforms = ("jsonl_decode", "secret_value_redaction")
    source_media_type = "application/x-ndjson"
    source_schema = "trufflehog-json/v3"
    result_sensitivity = DataSensitivity.RESTRICTED
    acquisition_parameter_names = ("concurrency", "max_depth")

    def _remember_failure_output(
        self,
        task: ScrapeTask,
        stdout: bytes,
        stderr: bytes,
    ) -> None:
        # Необработанный stdout может содержать действующие учётные данные. Вывод при
        # ошибке или частичном результате не должен попадать в обычный путь артефактов.
        return None

    def build_command(self, task: ScrapeTask) -> list[str]:
        parsed = urlsplit(str(task.target_url))
        if parsed.scheme not in {"http", "https"} or parsed.username or parsed.password:
            raise ToolOutputError(
                "TruffleHog repository URL must be credential-free http(s)"
            )
        return [
            self._binary_path,
            "--json",
            "--no-color",
            "--no-update",
            "--no-verification",
            "--concurrency",
            str(integer(task, "concurrency", default=2, minimum=1, maximum=8)),
            "git",
            str(task.target_url),
            "--max-depth",
            str(integer(task, "max_depth", default=100, minimum=1, maximum=10_000)),
        ]

    def build_environment(self, task: ScrapeTask) -> dict[str, str]:
        return _proxy_environment(self, task)

    def parse_output(self, task: ScrapeTask, stdout: bytes, stderr: bytes) -> dict[str, Any]:
        findings: list[dict[str, Any]] = []
        for line_number, raw_line in enumerate(stdout.decode("utf-8").splitlines(), 1):
            if not raw_line.strip():
                continue
            try:
                finding = strict_json_loads(raw_line)
            except json.JSONDecodeError as exc:
                raise ToolOutputError(
                    f"invalid TruffleHog JSONL on line {line_number}: {exc.msg}"
                ) from exc
            if not isinstance(finding, dict):
                raise ToolOutputError("TruffleHog JSONL entries must be objects")
            redacted_paths: list[dict[str, str]] = []
            findings.append(self._redact_secrets(finding, redacted_paths, path=""))
            if redacted_paths:
                findings[-1]["orchestration_redactions"] = redacted_paths
        return {
            "repository_url": str(task.target_url),
            "verification_enabled": False,
            "findings": findings,
        }

    @classmethod
    def _redact_secrets(
        cls,
        value: Any,
        redacted_paths: list[dict[str, str]],
        *,
        path: str,
    ) -> Any:
        if isinstance(value, dict):
            output: dict[str, Any] = {}
            for key, child in value.items():
                child_path = f"{path}/{key}"
                if key.lower() in {"raw", "rawv2", "secret", "password", "credential"}:
                    serialized = (
                        child
                        if isinstance(child, str)
                        else json.dumps(child, sort_keys=True)
                    )
                    redacted_paths.append(
                        {
                            "path": child_path,
                            "sha256": hashlib.sha256(serialized.encode("utf-8")).hexdigest(),
                        }
                    )
                    output[key] = "[REDACTED]"
                else:
                    output[key] = cls._redact_secrets(
                        child,
                        redacted_paths,
                        path=child_path,
                    )
            return output
        if isinstance(value, list):
            return [
                cls._redact_secrets(item, redacted_paths, path=f"{path}/{index}")
                for index, item in enumerate(value)
            ]
        return value
