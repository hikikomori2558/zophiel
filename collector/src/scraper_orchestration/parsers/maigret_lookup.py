from __future__ import annotations

from typing import Any

from pydantic import Field

from scraper_orchestration.core.contracts import DataSensitivity, ScrapedRecord, ScrapeTask
from scraper_orchestration.parsers.tool_utils import integer, proxy_url, string_list, username
from scraper_orchestration.storage.artifacts import ArtifactPayload
from scraper_orchestration.worker.tool_base import (
    ToolInvocationWorker,
    ToolOutputError,
    parse_json_lines,
)


class MaigretRecord(ScrapedRecord):
    data: dict[str, Any] = Field(description="Результаты наличия username, которые вернул Maigret.")


class MaigretWorker(ToolInvocationWorker):
    binary_path = "maigret"
    binary_env_var = "MAIGRET_BINARY_PATH"
    timeout_seconds = 300.0
    network_path = "http_proxy"
    proxy_environment_variable = "TOOL_HTTP_PROXY_URL"
    proxy_required = True
    tool_revision = "de7875d236ef457a2af9b66b3239b8902dd006cc"
    transport_transforms = ("jsonl_file_decode",)
    source_media_type = "application/x-ndjson"
    source_schema = "maigret-ndjson/0.6.3"
    result_sensitivity = DataSensitivity.RESTRICTED
    acquisition_parameter_names = ("username", "top_sites", "sites")
    max_source_file_bytes = 5_000_000

    def build_command(self, task: ScrapeTask) -> list[str]:
        handle = username(task)
        command = [
            self._binary_path,
            handle,
            "--json",
            "ndjson",
            "--folderoutput",
            str(self.task_workdir()),
            "--no-autoupdate",
            "--no-color",
            "--no-progressbar",
            "--top-sites",
            str(integer(task, "top_sites", default=500, minimum=1, maximum=5_000)),
        ]
        for site in string_list(task, "sites", maximum_items=50, maximum_item_length=100):
            command.extend(("--site", site))
        configured_proxy = proxy_url(task)
        if configured_proxy:
            command.extend(("--proxy", configured_proxy))
        return command

    def parse_output(
        self,
        task: ScrapeTask,
        stdout: bytes,
        stderr: bytes,
    ) -> dict[str, Any]:
        handle = username(task)
        reports = sorted(self.task_workdir().glob("report_*_ndjson.json"))
        if len(reports) != 1:
            raise ToolOutputError(
                f"Maigret created {len(reports)} NDJSON reports; expected exactly one"
            )
        if reports[0].stat().st_size > self.max_source_file_bytes:
            raise ToolOutputError("Maigret NDJSON report exceeds 5000000 bytes")
        return {
            "input_username": handle,
            "ndjson_records": parse_json_lines(reports[0].read_bytes()),
        }

    async def collect_success_artifacts(
        self,
        task: ScrapeTask,
        data: dict[str, Any],
        stdout: bytes,
        stderr: bytes,
    ) -> list[ArtifactPayload]:
        reports = sorted(self.task_workdir().glob("report_*_ndjson.json"))
        if len(reports) != 1:
            return []
        return [
            ArtifactPayload(
                kind="maigret_source_ndjson",
                content=reports[0].read_bytes(),
                content_type="application/x-ndjson",
                extension="ndjson",
                sensitivity=DataSensitivity.RESTRICTED,
            )
        ]
