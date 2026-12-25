from __future__ import annotations

import os
from typing import Any

from pydantic import Field

from scraper_orchestration.core.contracts import DataSensitivity, ScrapedRecord, ScrapeTask
from scraper_orchestration.parsers.tool_utils import ipv4_network, operator_capped_integer, ports
from scraper_orchestration.worker.tool_base import ToolInvocationWorker, parse_json_lines


class MasscanRecord(ScrapedRecord):
    data: dict[str, Any] = Field(description="Сырые наблюдения TCP SYN scan из Masscan.")


class MasscanWorker(ToolInvocationWorker):
    binary_path = "masscan"
    binary_env_var = "MASSCAN_BINARY_PATH"
    timeout_seconds = 900.0
    network_path = "raw_direct"
    max_stdout_bytes = 32_000_000
    tool_revision = "94e118ccd26c2fb263fb2fe731043f7b3240723c"
    transport_transforms = ("jsonl_decode",)
    source_media_type = "application/x-ndjson"
    source_schema = "masscan-ndjson/1.3.9-integration"
    result_sensitivity = DataSensitivity.RESTRICTED
    acquisition_parameter_names = ("cidr", "ports", "rate")

    def build_command(self, task: ScrapeTask) -> list[str]:
        target_cidr = ipv4_network(task)
        port_tokens = ports(task)
        command = [
            self._binary_path,
            target_cidr,
            "--ports",
            ",".join(port_tokens),
            "--rate",
            str(
                operator_capped_integer(
                    task,
                    "rate",
                    default=1_000,
                    minimum=1,
                    maximum=100_000,
                    cap_environment_variable="TOOL_MAX_RATE",
                )
            ),
            "--output-format",
            "ndjson",
            "--output-file",
            "-",
            "--output-flush",
        ]
        exclude_file = os.getenv("MASSCAN_EXCLUDE_FILE", "").strip()
        if exclude_file:
            command.extend(("--excludefile", exclude_file))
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
            "ports": ports(task),
            "observations": observations,
        }
