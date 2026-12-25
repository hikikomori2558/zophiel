from __future__ import annotations

import json
from typing import Any

from pydantic import Field

from scraper_orchestration.core.contracts import DataSensitivity, ScrapedRecord, ScrapeTask
from scraper_orchestration.parsers.tool_utils import integer, proxy_url, require_string, string_list
from scraper_orchestration.storage.artifacts import ArtifactPayload
from scraper_orchestration.worker.tool_base import (
    ToolInvocationWorker,
    ToolOutputError,
    strict_json_loads,
)


_SAFE_NETTACKER_MODULES = frozenset(
    {
        "http_html_title_scan",
        "server_version_vuln",
        "ssl_expired_certificate_vuln",
        "ssl_expiring_certificate_scan",
        "ssl_self_signed_certificate_vuln",
        "status_scan",
        "subdomain_scan",
        "web_technologies_scan",
    }
)


class NettackerRecord(ScrapedRecord):
    data: dict[str, Any] = Field(description="Находки information-gathering из OWASP Nettacker.")


class NettackerWorker(ToolInvocationWorker):
    binary_path = "nettacker"
    binary_env_var = "NETTACKER_BINARY_PATH"
    timeout_seconds = 900.0
    network_path = "partial_proxy"
    proxy_environment_variable = "TOOL_SOCKS_PROXY_URL"
    tool_revision = "09207f94b6b4410b25f65d64dc94fb7eb37ad77f"
    transport_transforms = ("json_file_decode",)
    source_schema = "nettacker-json/0.4.1"
    result_sensitivity = DataSensitivity.RESTRICTED
    acquisition_parameter_names = (
        "target",
        "request_timeout_seconds",
        "threads",
        "parallel_modules",
        "modules",
    )
    max_source_file_bytes = 5_000_000

    def build_command(self, task: ScrapeTask) -> list[str]:
        target = require_string(task, "target", max_length=2_048)
        report = self.task_workdir() / "nettacker-results.json"
        command = [
            self._binary_path,
            "--targets",
            target,
            "--output",
            str(report),
            "--timeout",
            str(integer(task, "request_timeout_seconds", default=5, minimum=1, maximum=60)),
            "--thread-per-host",
            str(integer(task, "threads", default=5, minimum=1, maximum=20)),
            "--parallel-module-scan",
            str(integer(task, "parallel_modules", default=2, minimum=1, maximum=10)),
        ]
        modules = string_list(
            task,
            "modules",
            maximum_items=len(_SAFE_NETTACKER_MODULES),
            allowed=_SAFE_NETTACKER_MODULES,
        )
        if modules:
            command.extend(("--modules", ",".join(modules)))
        else:
            # В закреплённой версии нет профиля `information_gathering`, хотя
            # устаревшая документация upstream всё ещё его упоминает. Я использую
            # один подтверждённый модуль с малым воздействием как заданный по умолчанию.
            command.extend(("--modules", "status_scan"))
        configured_proxy = proxy_url(
            task,
            schemes=frozenset({"socks4", "socks5"}),
        )
        if configured_proxy:
            command.extend(("--socks-proxy", configured_proxy))
        return command

    def parse_output(
        self,
        task: ScrapeTask,
        stdout: bytes,
        stderr: bytes,
    ) -> dict[str, Any]:
        report = self.task_workdir() / "nettacker-results.json"
        if not report.is_file():
            findings: list[Any] = []
        else:
            if report.stat().st_size > self.max_source_file_bytes:
                raise ToolOutputError("Nettacker JSON report exceeds 5000000 bytes")
            raw_report = report.read_bytes()
            if not raw_report.strip():
                return {"report": []}
            try:
                payload = strict_json_loads(raw_report.decode("utf-8"))
            except json.JSONDecodeError as exc:
                raise ToolOutputError(f"Nettacker report is invalid JSON: {exc.msg}") from exc
            if not isinstance(payload, list):
                raise ToolOutputError("Nettacker JSON report must be an array")
            findings = payload
        return {"report": findings}

    async def collect_success_artifacts(
        self,
        task: ScrapeTask,
        data: dict[str, Any],
        stdout: bytes,
        stderr: bytes,
    ) -> list[ArtifactPayload]:
        report = self.task_workdir() / "nettacker-results.json"
        if not report.is_file() or not report.stat().st_size:
            return []
        return [
            ArtifactPayload(
                kind="nettacker_source_json",
                content=report.read_bytes(),
                content_type="application/json",
                extension="json",
                sensitivity=DataSensitivity.RESTRICTED,
            )
        ]
