from __future__ import annotations

import os
from typing import Any

from pydantic import Field

from scraper_orchestration.core.contracts import DataSensitivity, ScrapedRecord, ScrapeTask
from scraper_orchestration.parsers.tool_utils import proxy_url, string_list
from scraper_orchestration.worker.tool_base import ToolInvocationWorker, parse_json_lines


_NUCLEI_SEVERITIES = frozenset({"info", "low", "medium", "high", "critical", "unknown"})


class NucleiRecord(ScrapedRecord):
    data: dict[str, Any] = Field(description="Находки HTTP-template, которые выдал Nuclei.")


class NucleiWorker(ToolInvocationWorker):
    binary_path = "nuclei"
    binary_env_var = "NUCLEI_BINARY_PATH"
    timeout_seconds = 900.0
    network_path = "http_proxy"
    proxy_environment_variable = "TOOL_HTTP_PROXY_URL"
    proxy_required = True
    tool_revision = "9c47e6c122415ecbc132a66a472c4c3828027a3a"
    transport_transforms = ("jsonl_decode",)
    source_media_type = "application/x-ndjson"
    source_schema = "nuclei-jsonl/3.11.0"
    result_sensitivity = DataSensitivity.RESTRICTED
    acquisition_parameter_names = ("tags", "severities", "template_ids")

    def build_command(self, task: ScrapeTask) -> list[str]:
        command = [
            self._binary_path,
            "-target",
            str(task.target_url),
            "-jsonl",
            "-silent",
            "-no-stdin",
            "-omit-raw",
            "-omit-template",
            "-disable-update-check",
            "-type",
            "http",
            "-templates",
            os.getenv("NUCLEI_TEMPLATES_DIR", "/opt/nuclei-templates"),
        ]
        tags = string_list(task, "tags", maximum_items=50, maximum_item_length=100)
        if tags:
            command.extend(("-tags", ",".join(tags)))
        severities = string_list(
            task,
            "severities",
            maximum_items=len(_NUCLEI_SEVERITIES),
            allowed=_NUCLEI_SEVERITIES,
        )
        if severities:
            command.extend(("-severity", ",".join(severities)))
        template_ids = string_list(task, "template_ids", maximum_items=100)
        if template_ids:
            command.extend(("-id", ",".join(template_ids)))
        configured_proxy = proxy_url(task)
        if configured_proxy:
            command.extend(("-proxy", configured_proxy, "-proxy-internal"))
        return command

    def parse_output(
        self,
        task: ScrapeTask,
        stdout: bytes,
        stderr: bytes,
    ) -> dict[str, Any]:
        return {"records": parse_json_lines(stdout)}
