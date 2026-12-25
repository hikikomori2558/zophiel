from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import signal
import tempfile
from abc import abstractmethod
from contextvars import ContextVar
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import urlsplit, urlunsplit

from scraper_orchestration.core.contracts import DataSensitivity, ScrapedRecord, ScrapeTask
from scraper_orchestration.core.exceptions import (
    ParsingDataError,
    ScraperError,
    TargetAuthorizationError,
)
from scraper_orchestration.core.tool_policy import approved_proxy_urls
from scraper_orchestration.core.task_scope import task_guard_scope
from scraper_orchestration.resilience.target_authorization import TargetAuthorizer
from scraper_orchestration.storage.artifacts import ArtifactPayload, ArtifactStoreBackend
from scraper_orchestration.worker.base import BaseScraperWorker


class ToolExecutionError(ScraperError):
    """CLI tool не запустился или завершился с ошибкой."""

    retryable = False

    def __init__(self, message: str, *, retryable: bool | None = None) -> None:
        super().__init__(message)
        self.retryable = self.__class__.retryable if retryable is None else retryable


class ToolTimeoutError(ToolExecutionError):
    """Subprocess превысил deadline инструмента."""

    retryable = True
    poisons_worker = True


class ToolOutputError(ParsingDataError):
    """Tool вернул output, который нельзя безопасно декодировать и сохранить."""


class ToolOutputLimitError(ToolOutputError):
    """Tool создал больше output, чем разрешает настроенный in-memory limit."""


_TASK_WORKDIR: ContextVar[Path | None] = ContextVar("tool_task_workdir", default=None)
_SENSITIVE_FLAG_NAMES = {
    "--socks-proxy",
    "--session-file",
    "--api-key",
    "--password",
    "--proxy",
    "--proxy-url",
    "--token",
    "-r",
    "-p",
    "-proxy",
}
_PROXY_ENV_NAMES = {
    "ALL_PROXY",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "all_proxy",
    "http_proxy",
    "https_proxy",
}
_SAFE_CHILD_ENV_NAMES = {
    "COMSPEC",
    "CURL_CA_BUNDLE",
    "HOME",
    "LANG",
    "LANGUAGE",
    "LC_ALL",
    "LC_CTYPE",
    "LC_MESSAGES",
    "NO_COLOR",
    "PATH",
    "PATHEXT",
    "PYTHONDONTWRITEBYTECODE",
    "PYTHONUNBUFFERED",
    "REQUESTS_CA_BUNDLE",
    "SHERLOCK_ENV",
    "SPIDERFOOT_CACHE",
    "SPIDERFOOT_DATA",
    "SPIDERFOOT_LOGS",
    "SSL_CERT_DIR",
    "SSL_CERT_FILE",
    "SYSTEMROOT",
    "TERM",
    "TMPDIR",
    "TZ",
    "TOUTATIS_SESSION_FILE",
    "WINDIR",
    "docker_env",
}


class _LimitedOutput:
    __slots__ = ("data", "truncated", "total_bytes")

    def __init__(self, data: bytes, *, truncated: bool, total_bytes: int) -> None:
        self.data = data
        self.truncated = truncated
        self.total_bytes = total_bytes


class ToolInvocationWorker(BaseScraperWorker):
    """Базовый worker для одного вызова CLI tool только через argv.

    Subclasses задают allow-listed payload contract через ``build_command``.
    Runner никогда не вызывает shell, ограничивает память stdout/stderr,
    создаёт отдельную рабочую директорию задачи и завершает всю process group
    при timeout или отмене.
    """

    binary_path: ClassVar[str]
    binary_env_var: ClassVar[str | None] = None
    timeout_seconds: ClassVar[float] = 120.0
    termination_grace_seconds: ClassVar[float] = 2.0
    max_stdout_bytes: ClassVar[int] = 8_000_000
    max_stderr_bytes: ClassVar[int] = 1_000_000
    allowed_exit_codes: ClassVar[frozenset[int]] = frozenset({0})
    retryable_exit_codes: ClassVar[frozenset[int]] = frozenset()
    network_path: ClassVar[str] = "direct"
    inherit_proxy_environment: ClassVar[bool] = False
    proxy_environment_variable: ClassVar[str | None] = None
    proxy_required: ClassVar[bool] = False
    tool_revision: ClassVar[str | None] = None
    transport_transforms: ClassVar[tuple[str, ...]] = ()
    success_artifacts_required: ClassVar[bool] = False
    source_media_type: ClassVar[str] = "application/json"
    source_schema: ClassVar[str | None] = None
    result_sensitivity: ClassVar[DataSensitivity] = DataSensitivity.INTERNAL
    acquisition_parameter_names: ClassVar[tuple[str, ...]] = ()

    def __init__(
        self,
        *args,
        binary_path: str | None = None,
        target_authorizer: TargetAuthorizer | None = None,
        artifact_store: ArtifactStoreBackend | None = None,
        **kwargs,
    ) -> None:
        super().__init__(*args, **kwargs)
        configured = binary_path
        if configured is None and self.binary_env_var:
            configured = os.getenv(self.binary_env_var)
        self._binary_path = configured or self.binary_path
        self.target_authorizer = target_authorizer
        self.artifact_store = artifact_store
        self._failure_artifacts: dict[str, list[ArtifactPayload]] = {}

    @abstractmethod
    def build_command(self, task: ScrapeTask) -> list[str]:
        """Возвращаю полный argv; значения никогда не склеиваются в shell string."""

    @abstractmethod
    def parse_output(
        self,
        task: ScrapeTask,
        stdout: bytes,
        stderr: bytes,
    ) -> dict[str, Any]:
        """Структурно декодирую output без семантической нормализации.

        Реализации ОБЯЗАНЫ сохранять source-native fields. Удаление ANSI,
        декодирование JSON/JSONL/CSV и security redaction относятся к transport;
        канонические сущности, identity resolution и confidence — нет.
        """

    def build_stdin(self, task: ScrapeTask) -> bytes | None:
        return None

    def build_environment(self, task: ScrapeTask) -> dict[str, str]:
        allowed_names = set(_SAFE_CHILD_ENV_NAMES)
        if self.inherit_proxy_environment:
            allowed_names.update(_PROXY_ENV_NAMES)
        environment = {
            name: value
            for name, value in os.environ.items()
            if name in allowed_names
        }
        return environment

    def result_metadata(self, task: ScrapeTask) -> dict[str, Any]:
        proxy_capable = self.network_path in {"http_proxy", "partial_proxy"}
        proxy_value = task.payload.get("proxy_url")
        proxy_configured = proxy_capable and isinstance(proxy_value, str) and bool(proxy_value)
        actual_network_path = self.network_path
        if proxy_configured:
            proxy_scheme = urlsplit(proxy_value).scheme.lower()
            actual_network_path = (
                f"partial_{proxy_scheme}_proxy"
                if self.network_path == "partial_proxy"
                else f"{proxy_scheme}_proxy"
            )
        elif proxy_capable:
            actual_network_path = (
                "partial_direct" if self.network_path == "partial_proxy" else "direct"
            )
        return {
            "worker": self.__class__.__name__,
            "tool_binary": Path(self._binary_path).name,
            "network_contract": self.network_path,
            "network_path": actual_network_path,
            "proxy_configured": proxy_configured,
            "transport_transforms": list(self.transport_transforms),
        }

    def acquisition_parameters(self, task: ScrapeTask) -> dict[str, Any]:
        parameters: dict[str, Any] = {}
        for name in self.acquisition_parameter_names:
            lowered = name.lower().replace("-", "_")
            if any(
                part in lowered
                for part in (
                    "api_key",
                    "authorization",
                    "cookie",
                    "credential",
                    "password",
                    "proxy",
                    "secret",
                    "session",
                    "token",
                )
            ):
                raise ToolExecutionError(
                    f"unsafe acquisition parameter declaration: {name!r}"
                )
            if name in task.payload:
                parameters[name] = task.payload[name]
        return parameters

    async def collect_success_artifacts(
        self,
        task: ScrapeTask,
        data: dict[str, Any],
        stdout: bytes,
        stderr: bytes,
    ) -> list[ArtifactPayload]:
        """Возвращаю bounded payloads, пока рабочая директория задачи существует."""

        return []

    def task_workdir(self) -> Path:
        workdir = _TASK_WORKDIR.get()
        if workdir is None:
            raise RuntimeError("task_workdir() is only available during a tool invocation")
        return workdir

    async def scrape(self, task: ScrapeTask) -> ScrapedRecord:
        if self.target_authorizer is not None:
            authorization = self.target_authorizer.authorize(task)
            if not authorization.allowed:
                raise TargetAuthorizationError(authorization.reason or "target_not_authorized")
        task = self._prepare_proxy_task(task)
        safe_prefix = re.sub(r"[^a-zA-Z0-9_.-]", "_", self.parser_type)[:40]
        with tempfile.TemporaryDirectory(prefix=f"{safe_prefix}-") as temporary_directory:
            workdir = Path(temporary_directory)
            token = _TASK_WORKDIR.set(workdir)
            stdout = b""
            stderr = b""
            try:
                argv = self.build_command(task)
                self._validate_argv(argv)
                stdin = self.build_stdin(task)
                environment = self.build_environment(task)
                self.log.info(
                    "tool_exec_started",
                    task_id=task.task_id,
                    argv=self._redacted_argv(argv),
                    network_path=self.network_path,
                )
                try:
                    proc = await asyncio.create_subprocess_exec(
                        *argv,
                        stdin=(
                            asyncio.subprocess.PIPE
                            if stdin is not None
                            else asyncio.subprocess.DEVNULL
                        ),
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                        cwd=workdir,
                        env=environment,
                        start_new_session=True,
                    )
                except FileNotFoundError as exc:
                    raise ToolExecutionError(f"binary not found: {argv[0]}") from exc
                except OSError as exc:
                    raise ToolExecutionError(f"failed to start {argv[0]}: {exc}") from exc

                try:
                    stdout_result, stderr_result, return_code = await asyncio.wait_for(
                        self._communicate_limited(proc, stdin),
                        timeout=self.timeout_seconds,
                    )
                except asyncio.TimeoutError as exc:
                    await self._terminate_process_group(proc)
                    raise ToolTimeoutError(
                        f"{Path(argv[0]).name} timed out after {self.timeout_seconds:g}s"
                    ) from exc
                except asyncio.CancelledError:
                    await self._terminate_process_group(proc)
                    raise
                except Exception:
                    await self._terminate_process_group(proc)
                    raise

                stdout = stdout_result.data
                stderr = stderr_result.data
                if stdout_result.truncated or stderr_result.truncated:
                    raise ToolOutputLimitError(
                        "tool output exceeded configured limit "
                        f"(stdout={stdout_result.total_bytes}, stderr={stderr_result.total_bytes})"
                    )
                if return_code not in self.allowed_exit_codes:
                    message = self._redact_task_secrets(
                        task,
                        stderr.decode(errors="replace").strip(),
                    ) or "no stderr"
                    raise ToolExecutionError(
                        f"{Path(argv[0]).name} exited {return_code}: {message[:500]}",
                        retryable=return_code in self.retryable_exit_codes,
                    )

                try:
                    data = self.parse_output(task, stdout, stderr)
                except ScraperError:
                    raise
                except (UnicodeError, ValueError, TypeError, json.JSONDecodeError) as exc:
                    raise ToolOutputError(
                        f"could not parse {Path(argv[0]).name} output: {exc}"
                    ) from exc

                metadata = self.result_metadata(task)
                metadata["tool_exit_code"] = return_code
                metadata["stdout_bytes"] = stdout_result.total_bytes
                metadata["stderr_bytes"] = stderr_result.total_bytes
                success_payloads = await self.collect_success_artifacts(
                    task,
                    data,
                    stdout,
                    stderr,
                )
                if success_payloads and self.artifact_store is None:
                    if self.success_artifacts_required:
                        raise ToolExecutionError(
                            f"{self.parser_type} requires a configured success artifact store"
                        )
                    artifact_refs = []
                elif success_payloads:
                    artifact_refs = await self.artifact_store.capture_success(
                        task=task,
                        artifacts=success_payloads,
                    )
                else:
                    artifact_refs = []
                return self.result_model(
                    task_id=task.task_id,
                    parser_type=task.parser_type,
                    tenant_id=task.tenant_id,
                    project_id=task.project_id,
                    campaign_id=task.campaign_id,
                    authorization_scope=(
                        task_guard_scope(task)
                        if self.target_authorizer is not None
                        else None
                    ),
                    correlation_id=task.correlation_id,
                    source_url=task.target_url,
                    data=data,
                    source_media_type=self.source_media_type,
                    source_schema=self.source_schema,
                    tool_revision=self.tool_revision or os.getenv("TOOL_REVISION"),
                    tool_image_digest=os.getenv("TOOL_IMAGE_DIGEST"),
                    sensitivity=self.result_sensitivity,
                    artifacts=artifact_refs,
                    acquisition_parameters=self.acquisition_parameters(task),
                    metadata=metadata,
                )
            except Exception:
                self._remember_failure_output(task, stdout, stderr)
                raise
            finally:
                _TASK_WORKDIR.reset(token)

    async def collect_failure_artifacts(
        self,
        task: ScrapeTask,
        exc: Exception,
    ) -> list[ArtifactPayload]:
        return self._failure_artifacts.pop(task.task_id, [])

    def _prepare_proxy_task(self, task: ScrapeTask) -> ScrapeTask:
        if self.proxy_environment_variable is None:
            return task

        configured = task.payload.get("proxy_url")
        if configured is None or (isinstance(configured, str) and not configured.strip()):
            configured = os.getenv(self.proxy_environment_variable, "").strip()

        if not configured:
            if self.proxy_required:
                raise ToolExecutionError(
                    f"{self.parser_type} requires an operator-approved proxy endpoint"
                )
            return task
        if not isinstance(configured, str):
            raise ToolExecutionError("payload.proxy_url must be a string")

        configured = configured.strip()
        approved = approved_proxy_urls(
            http_proxy_url=os.getenv("TOOL_HTTP_PROXY_URL"),
            socks_proxy_url=os.getenv("TOOL_SOCKS_PROXY_URL"),
            additional_proxy_urls=os.getenv("TOOL_ADDITIONAL_ALLOWED_PROXY_URLS"),
        )
        if configured not in approved:
            raise ToolExecutionError(
                f"{self.parser_type} proxy endpoint is not operator-approved"
            )

        payload = dict(task.payload)
        payload["proxy_url"] = configured
        return task.model_copy(update={"payload": payload})

    async def _communicate_limited(
        self,
        proc: asyncio.subprocess.Process,
        stdin: bytes | None,
    ) -> tuple[_LimitedOutput, _LimitedOutput, int]:
        if proc.stdout is None or proc.stderr is None:
            raise RuntimeError("subprocess pipes were not created")

        async def write_stdin() -> None:
            if stdin is None or proc.stdin is None:
                return
            proc.stdin.write(stdin)
            await proc.stdin.drain()
            proc.stdin.close()
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                await proc.stdin.wait_closed()

        stdout_task = asyncio.create_task(
            self._read_limited(proc.stdout, self.max_stdout_bytes),
            name=f"{self.parser_type}-stdout",
        )
        stderr_task = asyncio.create_task(
            self._read_limited(proc.stderr, self.max_stderr_bytes),
            name=f"{self.parser_type}-stderr",
        )
        try:
            await write_stdin()
            return_code = await proc.wait()
            stdout_result, stderr_result = await asyncio.gather(stdout_task, stderr_task)
            return stdout_result, stderr_result, return_code
        except BaseException:
            stdout_task.cancel()
            stderr_task.cancel()
            await asyncio.gather(stdout_task, stderr_task, return_exceptions=True)
            raise

    @staticmethod
    async def _read_limited(
        stream: asyncio.StreamReader,
        limit: int,
    ) -> _LimitedOutput:
        chunks: list[bytes] = []
        kept = 0
        total = 0
        while True:
            chunk = await stream.read(64 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if kept < limit:
                part = chunk[: limit - kept]
                chunks.append(part)
                kept += len(part)
        return _LimitedOutput(b"".join(chunks), truncated=total > limit, total_bytes=total)

    async def _terminate_process_group(self, proc: asyncio.subprocess.Process) -> None:
        if proc.returncode is not None:
            return
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=self.termination_grace_seconds)
            return
        except asyncio.TimeoutError:
            pass
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
        await proc.wait()

    @staticmethod
    def _validate_argv(argv: list[str]) -> None:
        if not isinstance(argv, list) or not argv:
            raise ToolExecutionError("build_command must return a non-empty list[str]")
        if not all(isinstance(value, str) and "\x00" not in value for value in argv):
            raise ToolExecutionError("build_command returned a non-string or NUL-containing argv")

    @classmethod
    def _redacted_argv(cls, argv: list[str]) -> list[str]:
        redacted: list[str] = []
        redact_next = False
        for argument in argv:
            if redact_next:
                redacted.append("<redacted>")
                redact_next = False
                continue
            name, separator, value = argument.partition("=")
            if name.lower() in _SENSITIVE_FLAG_NAMES:
                redacted.append(name + ("=<redacted>" if separator else ""))
                redact_next = not separator
                continue
            redacted.append(cls._redact_url_credentials(argument))
        return redacted

    @staticmethod
    def _redact_url_credentials(value: str) -> str:
        try:
            parsed = urlsplit(value)
        except ValueError:
            return value
        if not parsed.scheme or parsed.hostname is None or parsed.username is None:
            return value
        host = parsed.hostname
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        if parsed.port is not None:
            host = f"{host}:{parsed.port}"
        return urlunsplit(
            (parsed.scheme, f"<redacted>@{host}", parsed.path, parsed.query, parsed.fragment)
        )

    @staticmethod
    def _redact_task_secrets(task: ScrapeTask, value: str) -> str:
        redacted = value
        sensitive_parts = (
            "api_key",
            "authorization",
            "cookie",
            "credential",
            "password",
            "proxy_url",
            "secret",
            "session",
            "token",
        )

        def visit(node: Any, key: str = "") -> None:
            nonlocal redacted
            lowered = key.lower().replace("-", "_")
            if any(part in lowered for part in sensitive_parts):
                if isinstance(node, str) and node:
                    marker = (
                        "<redacted-proxy-url>"
                        if lowered == "proxy_url"
                        else f"<redacted-{key or 'secret'}>"
                    )
                    redacted = redacted.replace(node, marker)
                return
            if isinstance(node, dict):
                for child_key, child_value in node.items():
                    visit(child_value, str(child_key))
            elif isinstance(node, list):
                for child_value in node:
                    visit(child_value, key)

        visit(task.payload)
        visit(task.headers)
        return redacted

    def _remember_failure_output(
        self,
        task: ScrapeTask,
        stdout: bytes,
        stderr: bytes,
    ) -> None:
        def sanitized(content: bytes) -> bytes:
            return self._redact_task_secrets(
                task,
                content.decode(errors="replace"),
            ).encode()

        artifacts: list[ArtifactPayload] = []
        if stdout:
            artifacts.append(
                ArtifactPayload(
                    kind="tool_stdout",
                    content=sanitized(stdout),
                    content_type="text/plain; charset=utf-8",
                    extension="log",
                    sensitivity=self.result_sensitivity,
                )
            )
        if stderr:
            artifacts.append(
                ArtifactPayload(
                    kind="tool_stderr",
                    content=sanitized(stderr),
                    content_type="text/plain; charset=utf-8",
                    extension="log",
                    sensitivity=self.result_sensitivity,
                )
            )
        if artifacts:
            self._failure_artifacts[task.task_id] = artifacts


def parse_json_document(stdout: bytes) -> Any:
    text = stdout.decode("utf-8").strip()
    if not text:
        return []
    try:
        return strict_json_loads(text)
    except json.JSONDecodeError as exc:
        raise ToolOutputError(f"invalid JSON document at byte {exc.pos}") from exc
    except ValueError as exc:
        raise ToolOutputError(f"invalid JSON document: {exc}") from exc


def parse_json_lines(stdout: bytes) -> list[Any]:
    records: list[Any] = []
    for line_number, raw_line in enumerate(stdout.decode("utf-8").splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        try:
            records.append(strict_json_loads(line))
        except json.JSONDecodeError as exc:
            raise ToolOutputError(f"invalid JSONL on line {line_number}: {exc.msg}") from exc
        except ValueError as exc:
            raise ToolOutputError(f"invalid JSONL on line {line_number}: {exc}") from exc
    return records


def strict_json_loads(document: str | bytes) -> Any:
    def reject_non_json_constant(value: str) -> None:
        raise ValueError(f"non-finite number {value!r} is not valid JSON")

    return json.loads(document, parse_constant=reject_non_json_constant)
