from __future__ import annotations

import os
from typing import Any

from pydantic import Field

from scraper_orchestration.core.contracts import DataSensitivity, ScrapedRecord, ScrapeTask
from scraper_orchestration.parsers.tool_utils import (
    integer,
    ipv4_network,
    operator_capped_integer,
)
from scraper_orchestration.worker.tool_base import ToolInvocationWorker, parse_json_lines


class ZMapRecord(ScrapedRecord):
    data: dict[str, Any] = Field(description="Сырые наблюдения TCP SYN scan из ZMap.")


class ZMapWorker(ToolInvocationWorker):
    binary_path = "zmap"
    binary_env_var = "ZMAP_BINARY_PATH"
    timeout_seconds = 900.0
    network_path = "raw_direct"
    max_stdout_bytes = 32_000_000
    tool_revision = "4faff85cb524c6d8410a4906950c3b6f42507db1"
    transport_transforms = ("jsonl_decode",)
    source_media_type = "application/x-ndjson"
    source_schema = "zmap-json/development"
    result_sensitivity = DataSensitivity.RESTRICTED
    acquisition_parameter_names = ("cidr", "port", "rate", "cooldown_seconds")

    def build_command(self, task: ScrapeTask) -> list[str]:
        command = [
            self._binary_path,
            "--probe-module=tcp_synscan",
            f"--target-port={integer(task, 'port', default=80, minimum=1, maximum=65_535)}",
            "--output-module=json",
            "--output-file=-",
            "--output-filter=success = 1 && repeat = 0",
            "--rate="
            + str(
                operator_capped_integer(
                    task,
                    "rate",
                    default=1_000,
                    minimum=1,
                    maximum=100_000,
                    cap_environment_variable="TOOL_MAX_RATE",
                )
            ),
            "--cooldown-time="
            f"{integer(task, 'cooldown_seconds', default=8, minimum=1, maximum=60)}",
            ipv4_network(task),
        ]
        blocklist_file = os.getenv("ZMAP_BLOCKLIST_FILE", "").strip()
        if blocklist_file:
            command.insert(-1, f"--blocklist-file={blocklist_file}")
        return command

    def parse_output(
        self,
        task: ScrapeTask,
        stdout: bytes,
        stderr: bytes,
    ) -> dict[str, Any]:
        observations = parse_json_lines(stdout)
        return {
            "cidr": ipv4_network(task),
            "port": integer(task, "port", default=80, minimum=1, maximum=65_535),
            "observations": observations,
        }
