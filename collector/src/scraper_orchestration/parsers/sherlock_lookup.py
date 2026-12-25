from __future__ import annotations

import csv
from typing import Any
from urllib.parse import urlsplit

from pydantic import Field

from scraper_orchestration.core.contracts import DataSensitivity, ScrapedRecord, ScrapeTask
from scraper_orchestration.parsers.tool_utils import integer, proxy_url, string_list, username
from scraper_orchestration.storage.artifacts import ArtifactPayload
from scraper_orchestration.worker.tool_base import ToolInvocationWorker, ToolOutputError


class SherlockRecord(ScrapedRecord):
    data: dict[str, Any] = Field(description="Результаты наличия username, которые вернул Sherlock.")


class SherlockWorker(ToolInvocationWorker):
    binary_path = "sherlock"
    binary_env_var = "SHERLOCK_BINARY_PATH"
    timeout_seconds = 300.0
    network_path = "http_proxy"
    proxy_environment_variable = "TOOL_HTTP_PROXY_URL"
    proxy_required = True
    tool_revision = "206068dc7842665130c87e16e1535572d3d1a907"
    transport_transforms = ("csv_decode",)
    source_media_type = "text/csv"
    source_schema = "sherlock-csv/0.16.1"
    result_sensitivity = DataSensitivity.RESTRICTED
    acquisition_parameter_names = ("username", "request_timeout_seconds", "sites")
    max_source_file_bytes = 5_000_000

    def build_command(self, task: ScrapeTask) -> list[str]:
        handle = username(task)
        command = [
            self._binary_path,
            handle,
            "--csv",
            "--folderoutput",
            str(self.task_workdir()),
            "--print-found",
            "--no-color",
            "--local",
            "--timeout",
            str(integer(task, "request_timeout_seconds", default=30, minimum=1, maximum=120)),
        ]
        for site in string_list(task, "sites", maximum_items=50, maximum_item_length=100):
            command.extend(("--site", site))
        configured_proxy = proxy_url(task)
        if configured_proxy:
            command.extend(("--proxy", configured_proxy))
        return command

    def build_environment(self, task: ScrapeTask) -> dict[str, str]:
        environment = super().build_environment(task)
        configured_proxy = proxy_url(task)
        if configured_proxy:
            environment["ALL_PROXY"] = configured_proxy
            if urlsplit(configured_proxy).scheme in {"http", "https"}:
                environment["HTTP_PROXY"] = configured_proxy
                environment["HTTPS_PROXY"] = configured_proxy
        return environment

    def parse_output(
        self,
        task: ScrapeTask,
        stdout: bytes,
        stderr: bytes,
    ) -> dict[str, Any]:
        handle = username(task)
        report = self.task_workdir() / f"{handle}.csv"
        if not report.is_file():
            raise ToolOutputError("Sherlock did not create its expected CSV report")
        if report.stat().st_size > self.max_source_file_bytes:
            raise ToolOutputError("Sherlock CSV report exceeds 5000000 bytes")
        with report.open("r", encoding="utf-8", newline="") as file_handle:
            rows = list(csv.DictReader(file_handle))
        required = {"username", "name", "url_user", "exists"}
        if rows and not required.issubset(rows[0]):
            raise ToolOutputError("Sherlock CSV schema is missing required columns")
        return {"input_username": handle, "csv_rows": rows}

    async def collect_success_artifacts(
        self,
        task: ScrapeTask,
        data: dict[str, Any],
        stdout: bytes,
        stderr: bytes,
    ) -> list[ArtifactPayload]:
        report = self.task_workdir() / f"{username(task)}.csv"
        if not report.is_file():
            return []
        return [
            ArtifactPayload(
                kind="sherlock_source_csv",
                content=report.read_bytes(),
                content_type="text/csv; charset=utf-8",
                extension="csv",
                sensitivity=DataSensitivity.RESTRICTED,
            )
        ]
