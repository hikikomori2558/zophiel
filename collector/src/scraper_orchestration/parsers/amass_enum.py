from __future__ import annotations

import os
from typing import Any

from pydantic import Field

from scraper_orchestration.core.contracts import DataSensitivity, ScrapedRecord, ScrapeTask
from scraper_orchestration.parsers.tool_utils import boolean, domain, integer, proxy_url
from scraper_orchestration.worker.tool_base import ToolInvocationWorker, parse_json_lines


class AmassRecord(ScrapedRecord):
    data: dict[str, Any] = Field(description="Исходные имена, которые экспортировал Amass v5 subs.")


class AmassWorker(ToolInvocationWorker):
    binary_path = "python"
    binary_env_var = "AMASS_WRAPPER_PYTHON_PATH"
    timeout_seconds = 1_800.0
    network_path = "partial_proxy"
    proxy_environment_variable = "TOOL_HTTP_PROXY_URL"
    proxy_required = True
    tool_revision = "79299dce87b0085db0f2f4ef3e9c52cccb49f514"
    transport_transforms = ("text_line_to_json_object", "jsonl_decode")
    source_media_type = "text/plain"
    source_schema = "amass-v5-subs-names/5.1.1"
    result_sensitivity = DataSensitivity.RESTRICTED
    acquisition_parameter_names = ("domain", "idle_timeout_minutes", "active")

    def build_command(self, task: ScrapeTask) -> list[str]:
        command = [
            self._binary_path,
            "-m",
            "scraper_orchestration.tool_wrappers.amass_v5",
            "--amass-binary",
            os.getenv("AMASS_BINARY_PATH", "amass"),
            "--domain",
            domain(task),
            "--workdir",
            str(self.task_workdir()),
            "--idle-timeout-minutes",
            str(integer(task, "idle_timeout_minutes", default=10, minimum=1, maximum=60)),
        ]
        if boolean(task, "active", default=False):
            command.append("--active")
        return command

    def build_environment(self, task: ScrapeTask) -> dict[str, str]:
        environment = super().build_environment(task)
        configured_proxy = proxy_url(task, schemes=frozenset({"http", "https"}))
        if configured_proxy:
            environment["HTTP_PROXY"] = configured_proxy
            environment["HTTPS_PROXY"] = configured_proxy
        return environment

    def parse_output(
        self,
        task: ScrapeTask,
        stdout: bytes,
        stderr: bytes,
    ) -> dict[str, Any]:
        records = parse_json_lines(stdout)
        return {
            "input_domain": domain(task),
            "records": records,
        }
