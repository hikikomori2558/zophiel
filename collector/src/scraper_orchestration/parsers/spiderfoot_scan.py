from __future__ import annotations

import os
from typing import Any

from pydantic import Field

from scraper_orchestration.core.contracts import DataSensitivity, ScrapedRecord, ScrapeTask
from scraper_orchestration.parsers.tool_utils import (
    ensure_choice,
    integer,
    ip_or_domain,
    proxy_url,
    require_string,
    string_list,
)
from scraper_orchestration.worker.tool_base import ToolInvocationWorker, parse_json_document


class SpiderFootRecord(ScrapedRecord):
    data: dict[str, Any] = Field(description="OSINT-события, которые выдал SpiderFoot.")


class SpiderFootWorker(ToolInvocationWorker):
    binary_path = "python"
    binary_env_var = "SPIDERFOOT_PYTHON_PATH"
    timeout_seconds = 900.0
    network_path = "partial_proxy"
    proxy_environment_variable = "TOOL_HTTP_PROXY_URL"
    proxy_required = True
    allowed_exit_codes = frozenset({0})
    tool_revision = "0f815a203afebf05c98b605dba5cf0475a0ee5fd"
    transport_transforms = ("json_decode", "runtime_proxy_config_injection")
    source_schema = "spiderfoot-json-events/4.0.0"
    result_sensitivity = DataSensitivity.RESTRICTED
    acquisition_parameter_names = (
        "target",
        "max_threads",
        "modules",
        "use_case",
        "event_types",
    )

    def build_command(self, task: ScrapeTask) -> list[str]:
        target = ip_or_domain(require_string(task, "target"), field_name="payload.target")
        command = [
            self._binary_path,
            "-m",
            "scraper_orchestration.tool_wrappers.spiderfoot",
            "-q",
            "-s",
            target,
            "-o",
            "json",
            "-max-threads",
            str(integer(task, "max_threads", default=3, minimum=1, maximum=20)),
        ]
        modules = string_list(task, "modules", maximum_items=50, maximum_item_length=100)
        if modules:
            command.extend(("-m", ",".join(modules)))
        else:
            command.extend(
                (
                    "-u",
                    ensure_choice(
                        task,
                        "use_case",
                        frozenset({"passive", "footprint", "investigate"}),
                        default="passive",
                    ),
                )
            )
        event_types = string_list(task, "event_types", maximum_items=100)
        if event_types:
            command.extend(("-t", ",".join(event_types), "-f"))
        return command

    def build_environment(self, task: ScrapeTask) -> dict[str, str]:
        environment = super().build_environment(task)
        configured_proxy = proxy_url(task)
        if configured_proxy:
            environment["TOOL_TASK_PROXY_URL"] = configured_proxy
        spiderfoot_path = os.getenv("SPIDERFOOT_SOURCE_PATH", "/opt/spiderfoot")
        existing_pythonpath = environment.get("PYTHONPATH", "")
        environment["PYTHONPATH"] = os.pathsep.join(
            part for part in (spiderfoot_path, existing_pythonpath) if part
        )
        return environment

    def parse_output(
        self,
        task: ScrapeTask,
        stdout: bytes,
        stderr: bytes,
    ) -> dict[str, Any]:
        events = parse_json_document(stdout)
        if not isinstance(events, list):
            raise ValueError("SpiderFoot JSON output must be an array")
        return {"events": events}
