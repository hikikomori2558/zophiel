from __future__ import annotations

import os
import re
from typing import Any
from urllib.parse import urlsplit

from pydantic import Field

from scraper_orchestration.core.contracts import (
    DataSensitivity,
    ScrapedRecord,
    ScrapeTask,
)
from scraper_orchestration.parsers.tool_utils import (
    boolean,
    integer,
    proxy_url,
    require_string,
    username,
)
from scraper_orchestration.storage.artifacts import ArtifactPayload
from scraper_orchestration.worker.tool_base import (
    ToolExecutionError,
    ToolInvocationWorker,
    ToolOutputError,
    parse_json_document,
)


_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


def _http_proxy_environment(worker: ToolInvocationWorker, task: ScrapeTask) -> dict[str, str]:
    environment = ToolInvocationWorker.build_environment(worker, task)
    configured_proxy = proxy_url(task, schemes=frozenset({"http", "https"}))
    if configured_proxy:
        environment["HTTP_PROXY"] = configured_proxy
        environment["HTTPS_PROXY"] = configured_proxy
        environment["ALL_PROXY"] = configured_proxy
    return environment


def _json_object(stdout: bytes) -> dict[str, Any]:
    document = parse_json_document(stdout)
    if not isinstance(document, dict):
        raise ToolOutputError("wrapper output must be one JSON object")
    return document


class HoleheRecord(ScrapedRecord):
    data: dict[str, Any] = Field(description="Исходные ответы модулей Holehe.")


class HoleheWorker(ToolInvocationWorker):
    binary_path = "python"
    binary_env_var = "HOLEHE_WRAPPER_PYTHON_PATH"
    timeout_seconds = 180.0
    network_path = "http_proxy"
    proxy_environment_variable = "TOOL_HTTP_PROXY_URL"
    proxy_required = True
    tool_revision = "14da70f588538936b20d238783c5e28a0772a2b3"
    transport_transforms = ("json_decode", "runtime_update_bypass")
    source_schema = "holehe-module-response/1.61"
    result_sensitivity = DataSensitivity.RESTRICTED
    acquisition_parameter_names = ("email", "request_timeout_seconds")

    def build_command(self, task: ScrapeTask) -> list[str]:
        email = require_string(task, "email", max_length=320)
        if not _EMAIL_RE.fullmatch(email):
            raise ToolOutputError("payload.email must be a syntactically valid email address")
        timeout = integer(task, "request_timeout_seconds", default=10, minimum=1, maximum=60)
        return [
            self._binary_path,
            "-m",
            "scraper_orchestration.tool_wrappers.holehe_json",
            email,
            "--timeout",
            str(timeout),
        ]

    def build_environment(self, task: ScrapeTask) -> dict[str, str]:
        return _http_proxy_environment(self, task)

    def parse_output(self, task: ScrapeTask, stdout: bytes, stderr: bytes) -> dict[str, Any]:
        return _json_object(stdout)


class IgnorantRecord(ScrapedRecord):
    data: dict[str, Any] = Field(description="Исходные ответы модулей Ignorant.")


class IgnorantWorker(ToolInvocationWorker):
    binary_path = "python"
    binary_env_var = "IGNORANT_WRAPPER_PYTHON_PATH"
    timeout_seconds = 120.0
    network_path = "http_proxy"
    proxy_environment_variable = "TOOL_HTTP_PROXY_URL"
    proxy_required = True
    tool_revision = "40b3eb734ef3d55e6d16eb314e49dbf520fa1f64"
    transport_transforms = ("json_decode", "runtime_update_bypass")
    source_schema = "ignorant-module-response/1.2"
    result_sensitivity = DataSensitivity.RESTRICTED
    acquisition_parameter_names = (
        "country_code",
        "phone",
        "request_timeout_seconds",
    )

    def build_command(self, task: ScrapeTask) -> list[str]:
        country_code = require_string(task, "country_code", max_length=4)
        phone = require_string(task, "phone", max_length=32)
        if not country_code.isdigit() or not phone.isdigit():
            raise ToolOutputError("payload.country_code and payload.phone must contain digits only")
        timeout = integer(task, "request_timeout_seconds", default=10, minimum=1, maximum=60)
        return [
            self._binary_path,
            "-m",
            "scraper_orchestration.tool_wrappers.ignorant_json",
            country_code,
            phone,
            "--timeout",
            str(timeout),
        ]

    def build_environment(self, task: ScrapeTask) -> dict[str, str]:
        return _http_proxy_environment(self, task)

    def parse_output(self, task: ScrapeTask, stdout: bytes, stderr: bytes) -> dict[str, Any]:
        return _json_object(stdout)


class ToutatisRecord(ScrapedRecord):
    data: dict[str, Any] = Field(description="Исходные ответы Instagram API из Toutatis.")


class ToutatisWorker(ToolInvocationWorker):
    binary_path = "python"
    binary_env_var = "TOUTATIS_WRAPPER_PYTHON_PATH"
    timeout_seconds = 90.0
    network_path = "http_proxy"
    proxy_environment_variable = "TOOL_HTTP_PROXY_URL"
    proxy_required = True
    tool_revision = "d99967155e59966a560877148273ca0ff9f28508"
    transport_transforms = ("json_decode", "secret_file_indirection")
    source_schema = "toutatis-instagram-response/1.31"
    result_sensitivity = DataSensitivity.RESTRICTED
    acquisition_parameter_names = (
        "username",
        "instagram_id",
        "request_timeout_seconds",
        "advanced_lookup",
    )

    def build_command(self, task: ScrapeTask) -> list[str]:
        session_file = os.getenv("TOUTATIS_SESSION_FILE", "").strip()
        if not session_file:
            raise ToolExecutionError(
                "TOUTATIS_SESSION_FILE must reference an operator-mounted secret file"
            )
        command = [
            self._binary_path,
            "-m",
            "scraper_orchestration.tool_wrappers.toutatis_json",
            "--session-file",
            session_file,
            "--timeout",
            str(integer(task, "request_timeout_seconds", default=30, minimum=5, maximum=60)),
        ]
        if task.payload.get("instagram_id") is not None:
            instagram_id = require_string(task, "instagram_id", max_length=32)
            if not instagram_id.isdigit():
                raise ToolOutputError("payload.instagram_id must contain digits only")
            command.extend(("--id", instagram_id))
        else:
            command.extend(("--username", username(task)))
        if boolean(task, "advanced_lookup", default=False):
            command.append("--advanced")
        return command

    def build_environment(self, task: ScrapeTask) -> dict[str, str]:
        return _http_proxy_environment(self, task)

    def parse_output(self, task: ScrapeTask, stdout: bytes, stderr: bytes) -> dict[str, Any]:
        return _json_object(stdout)


class FavFreakRecord(ScrapedRecord):
    data: dict[str, Any] = Field(description="Сырое наблюдение fetch и hash фавикона.")


class FavFreakWorker(ToolInvocationWorker):
    binary_path = "python"
    binary_env_var = "FAVFREAK_WRAPPER_PYTHON_PATH"
    timeout_seconds = 90.0
    network_path = "http_proxy"
    proxy_environment_variable = "TOOL_HTTP_PROXY_URL"
    proxy_required = True
    tool_revision = "8acea5ef7e2dba9a92e6fcec15404022a70315e5"
    transport_transforms = ("json_decode", "tls_verification_enforcement")
    source_schema = "favfreak-favicon-hash/v1"
    success_artifacts_required = True
    acquisition_parameter_names = ("request_timeout_seconds",)

    def build_command(self, task: ScrapeTask) -> list[str]:
        parsed = urlsplit(str(task.target_url))
        if parsed.scheme not in {"http", "https"}:
            raise ToolOutputError("FavFreak target must use http or https")
        timeout = integer(task, "request_timeout_seconds", default=10, minimum=1, maximum=60)
        return [
            self._binary_path,
            "-m",
            "scraper_orchestration.tool_wrappers.favfreak_json",
            "--url",
            str(task.target_url),
            "--output",
            str(self.task_workdir() / "favicon.bin"),
            "--timeout",
            str(timeout),
        ]

    def build_environment(self, task: ScrapeTask) -> dict[str, str]:
        return _http_proxy_environment(self, task)

    def parse_output(self, task: ScrapeTask, stdout: bytes, stderr: bytes) -> dict[str, Any]:
        return _json_object(stdout)

    async def collect_success_artifacts(
        self,
        task: ScrapeTask,
        data: dict[str, Any],
        stdout: bytes,
        stderr: bytes,
    ) -> list[ArtifactPayload]:
        favicon = self.task_workdir() / "favicon.bin"
        if not favicon.is_file() or favicon.is_symlink():
            raise ToolOutputError("FavFreak wrapper did not create a regular favicon artifact")
        if favicon.stat().st_size > 1_000_000:
            raise ToolOutputError("FavFreak favicon artifact exceeds 1000000 bytes")
        return [
            ArtifactPayload(
                kind="favicon_source_bytes",
                content=favicon.read_bytes(),
                content_type=str(data.get("content_type") or "application/octet-stream"),
                extension="bin",
            )
        ]
