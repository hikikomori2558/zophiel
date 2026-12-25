from __future__ import annotations

from typing import Any

from pydantic import Field

from scraper_orchestration.core.contracts import DataSensitivity, ScrapedRecord, ScrapeTask
from scraper_orchestration.parsers.tool_utils import ensure_choice, integer, optional_string
from scraper_orchestration.worker.tool_base import ToolInvocationWorker, parse_json_lines


class IvreRecord(ScrapedRecord):
    data: dict[str, Any] = Field(description="Host records, прочитанные read-only запросом из IVRE.")


class IvreQueryWorker(ToolInvocationWorker):
    binary_path = "ivre"
    binary_env_var = "IVRE_BINARY_PATH"
    timeout_seconds = 120.0
    network_path = "local_database"
    tool_revision = "da1a2f5a0f0896151349e2464d52de3a80eaf811"
    transport_transforms = ("jsonl_decode",)
    source_media_type = "application/x-ndjson"
    source_schema = "ivre-query-json/master"
    result_sensitivity = DataSensitivity.RESTRICTED
    acquisition_parameter_names = ("query", "host", "service", "port", "limit")

    def result_metadata(self, task: ScrapeTask) -> dict[str, Any]:
        metadata = super().result_metadata(task)
        mode = ensure_choice(
            task,
            "query",
            frozenset({"scancli", "view"}),
            default="scancli",
        )
        metadata["authoritative_source"] = False
        metadata["source_derivation"] = (
            "ivre_consolidated_view" if mode == "view" else "ivre_scan_record_query"
        )
        return metadata

    def build_command(self, task: ScrapeTask) -> list[str]:
        mode = ensure_choice(task, "query", frozenset({"scancli", "view"}), default="scancli")
        command = [
            self._binary_path,
            mode,
            "--json",
            "--no-screenshots",
            "--limit",
            str(integer(task, "limit", default=1_000, minimum=1, maximum=10_000)),
        ]
        host = optional_string(task, "host", max_length=253)
        if host:
            command.extend(("--host", host))
        service = optional_string(task, "service", max_length=100)
        if service:
            command.extend(("--service", service))
        if task.payload.get("port") is not None:
            command.extend(
                (
                    "--port",
                    str(integer(task, "port", default=80, minimum=1, maximum=65_535)),
                )
            )
        return command

    def parse_output(
        self,
        task: ScrapeTask,
        stdout: bytes,
        stderr: bytes,
    ) -> dict[str, Any]:
        records = parse_json_lines(stdout)
        return {
            "query_mode": ensure_choice(
                task,
                "query",
                frozenset({"scancli", "view"}),
                default="scancli",
            ),
            "records": records,
        }
