from __future__ import annotations

import os
from typing import Any

from pydantic import Field

from scraper_orchestration.core.contracts import DataSensitivity, ScrapedRecord, ScrapeTask
from scraper_orchestration.parsers.tool_utils import boolean, ip_or_domain, require_string
from scraper_orchestration.worker.tool_base import (
    ToolInvocationWorker,
    ToolOutputError,
    parse_json_lines,
)


_ZGRAB2_PROTOCOLS = frozenset(
    {
        "amqp091",
        "bacnet",
        "banner",
        "dnp3",
        "ftp",
        "http",
        "imap",
        "ipp",
        "jarm",
        "memcached",
        "modbus",
        "mongodb",
        "mqtt",
        "mssql",
        "mysql",
        "ntp",
        "oracle",
        "pop3",
        "postgres",
        "rdp",
        "redis",
        "smb",
        "smtp",
        "ssh",
        "telnet",
        "tls",
    }
)


class ZGrab2Record(ScrapedRecord):
    data: dict[str, Any] = Field(description="Application-layer service grab, который создал ZGrab2.")


class ZGrab2Worker(ToolInvocationWorker):
    binary_path = "zgrab2"
    binary_env_var = "ZGRAB2_BINARY_PATH"
    timeout_seconds = 300.0
    network_path = "direct_tcp"
    tool_revision = "e8fbc9eff2304403c3c574af3d6b65abfc2032b3"
    transport_transforms = ("jsonl_decode",)
    source_media_type = "application/x-ndjson"
    source_schema = "zgrab2-json/master"
    result_sensitivity = DataSensitivity.RESTRICTED
    acquisition_parameter_names = ("source_scan_task_id", "service", "use_https")

    @staticmethod
    def _service(task: ScrapeTask) -> tuple[str, int, str]:
        source_task_id = task.payload.get("source_scan_task_id")
        service = task.payload.get("service")
        if not isinstance(source_task_id, str) or not source_task_id.strip():
            raise ToolOutputError("payload.source_scan_task_id is required for ZGrab2")
        if not isinstance(service, dict):
            raise ToolOutputError("payload.service must be a discovered service object")
        host = ip_or_domain(service.get("host"), field_name="payload.service.host")
        port = service.get("port")
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65_535:
            raise ToolOutputError("payload.service.port must be between 1 and 65535")
        protocol = service.get("protocol", "banner")
        if not isinstance(protocol, str) or protocol not in _ZGRAB2_PROTOCOLS:
            raise ToolOutputError(
                f"payload.service.protocol must be one of {sorted(_ZGRAB2_PROTOCOLS)}"
            )
        return host, port, protocol

    def build_command(self, task: ScrapeTask) -> list[str]:
        _, port, protocol = self._service(task)
        command = [
            self._binary_path,
            "--output-file=-",
            "--log-file=/dev/null",
            "--metadata-file=/dev/null",
            "--status-updates-file=/dev/null",
            "--flush",
        ]
        blocklist_file = os.getenv("ZGRAB2_BLOCKLIST_FILE", "").strip()
        if blocklist_file:
            command.extend(("--blocklist-file", blocklist_file))
        command.extend((protocol, "--port", str(port)))
        if protocol == "http" and boolean(task, "use_https", default=False):
            command.append("--use-https")
        return command

    def build_stdin(self, task: ScrapeTask) -> bytes:
        host, _, _ = self._service(task)
        return f"{host}\n".encode()

    def parse_output(
        self,
        task: ScrapeTask,
        stdout: bytes,
        stderr: bytes,
    ) -> dict[str, Any]:
        host, port, protocol = self._service(task)
        records = parse_json_lines(stdout)
        return {
            "source_scan_task_id": require_string(task, "source_scan_task_id"),
            "service": {"host": host, "port": port, "protocol": protocol},
            "records": records,
        }
