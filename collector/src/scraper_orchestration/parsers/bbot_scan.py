from __future__ import annotations

from typing import Any

from pydantic import Field

from scraper_orchestration.core.contracts import DataSensitivity, ScrapedRecord, ScrapeTask
from scraper_orchestration.parsers.tool_utils import (
    boolean,
    ensure_choice,
    proxy_url,
    require_string,
    string_list,
)
from scraper_orchestration.worker.tool_base import ToolInvocationWorker, parse_json_lines


_BBOT_PRESETS = frozenset({"subdomain-enum", "email-enum", "spider", "web"})


class BbotRecord(ScrapedRecord):
    data: dict[str, Any] = Field(description="Исходный поток событий BBOT.")


class BbotWorker(ToolInvocationWorker):
    binary_path = "bbot"
    binary_env_var = "BBOT_BINARY_PATH"
    timeout_seconds = 900.0
    network_path = "partial_proxy"
    proxy_environment_variable = "TOOL_HTTP_PROXY_URL"
    proxy_required = True
    tool_revision = "5355bd1f968b73f06f9d99ada2be5c095e6c5dbe"
    transport_transforms = ("jsonl_decode",)
    source_media_type = "application/x-ndjson"
    source_schema = "bbot-json-events/v3"
    result_sensitivity = DataSensitivity.RESTRICTED
    acquisition_parameter_names = ("target", "preset", "passive_only", "modules")

    def build_command(self, task: ScrapeTask) -> list[str]:
        target = require_string(task, "target", max_length=2_048)
        command = [
            self._binary_path,
            "--targets",
            target,
            "--preset",
            ensure_choice(task, "preset", _BBOT_PRESETS, default="subdomain-enum"),
            "--silent",
            "--yes",
            "--json",
            "--no-deps",
            "--output-dir",
            str(self.task_workdir()),
            "--exclude-output-modules",
            "csv",
            "txt",
        ]
        if boolean(task, "passive_only", default=True):
            command.extend(("--require-flags", "passive"))
        modules = string_list(task, "modules", maximum_items=50, maximum_item_length=100)
        if modules:
            command.extend(("--modules", *modules))
        configured_proxy = proxy_url(task, schemes=frozenset({"http", "https"}))
        if configured_proxy:
            command.extend(("--proxy", configured_proxy))
        return command

    def parse_output(
        self,
        task: ScrapeTask,
        stdout: bytes,
        stderr: bytes,
    ) -> dict[str, Any]:
        events = parse_json_lines(stdout)
        return {"events": events}
