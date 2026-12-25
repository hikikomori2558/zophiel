from __future__ import annotations

import asyncio
import os
import signal
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

from scraper_orchestration.core.contracts import ScrapedRecord, ScrapeTask
from scraper_orchestration.worker.tool_base import (
    ToolExecutionError,
    ToolInvocationWorker,
    ToolOutputError,
    ToolOutputLimitError,
    ToolTimeoutError,
    parse_json_lines,
)


class PythonToolWorker(ToolInvocationWorker):
    binary_path = sys.executable

    def build_command(self, task: ScrapeTask) -> list[str]:
        script = task.payload["script"]
        arguments = task.payload.get("arguments", [])
        return [self._binary_path, script, *arguments]

    def parse_output(
        self,
        task: ScrapeTask,
        stdout: bytes,
        stderr: bytes,
    ) -> dict[str, Any]:
        return {"records": parse_json_lines(stdout)}


class RequiredProxyPythonToolWorker(PythonToolWorker):
    network_path = "http_proxy"
    proxy_environment_variable = "TOOL_HTTP_PROXY_URL"
    proxy_required = True


def _write_helper(tmp_path: Path, source: str, *, name: str = "helper.py") -> Path:
    script = tmp_path / name
    script.write_text(textwrap.dedent(source), encoding="utf-8")
    return script


def _task(script: Path, *, arguments: list[str] | None = None) -> ScrapeTask:
    return ScrapeTask(
        task_id="tool-task",
        target_url="https://example.test/",
        parser_type="python_tool",
        payload={"script": str(script), "arguments": arguments or []},
    )


def _worker(*, binary_path: str | None = None) -> PythonToolWorker:
    return PythonToolWorker(
        "python_tool",
        object(),  # type: ignore[arg-type]
        result_model=ScrapedRecord,
        max_retries=0,
        binary_path=binary_path,
    )


def _proxy_worker() -> RequiredProxyPythonToolWorker:
    return RequiredProxyPythonToolWorker(
        "python_tool",
        object(),  # type: ignore[arg-type]
        result_model=ScrapedRecord,
        max_retries=0,
    )


def test_child_environment_does_not_inherit_orchestration_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("REDIS_URL", "redis://redis:6379/0")
    monkeypatch.setenv("PROXY_CORE_MANAGEMENT_TOKEN", "management-secret")
    monkeypatch.setenv("API_TOKEN", "api-secret")
    monkeypatch.setenv("PATH", "/safe/bin")

    environment = _worker().build_environment(
        ScrapeTask(
            target_url="https://example.test/",
            parser_type="python_tool",
        )
    )

    assert environment["PATH"] == "/safe/bin"
    assert "REDIS_URL" not in environment
    assert "PROXY_CORE_MANAGEMENT_TOKEN" not in environment
    assert "API_TOKEN" not in environment


@pytest.mark.asyncio
async def test_proxy_required_worker_fills_null_from_operator_default(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = _write_helper(tmp_path, 'print("{}")')
    task = _task(script)
    task.payload["proxy_url"] = None
    monkeypatch.setenv("TOOL_HTTP_PROXY_URL", "http://approved-proxy:8080")

    result = await _proxy_worker().scrape(task)

    assert result.metadata["proxy_configured"] is True
    assert result.metadata["network_path"] == "http_proxy"


@pytest.mark.asyncio
async def test_proxy_required_worker_rejects_missing_proxy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = _write_helper(tmp_path, 'print("{}")')
    monkeypatch.delenv("TOOL_HTTP_PROXY_URL", raising=False)
    monkeypatch.delenv("TOOL_SOCKS_PROXY_URL", raising=False)
    monkeypatch.delenv("TOOL_ADDITIONAL_ALLOWED_PROXY_URLS", raising=False)

    with pytest.raises(ToolExecutionError, match="requires an operator-approved proxy"):
        await _proxy_worker().scrape(_task(script))


@pytest.mark.asyncio
async def test_proxy_worker_rejects_unapproved_task_endpoint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = _write_helper(tmp_path, 'print("{}")')
    task = _task(script)
    task.payload["proxy_url"] = "http://unapproved-proxy:8080"
    monkeypatch.setenv("TOOL_HTTP_PROXY_URL", "http://approved-proxy:8080")
    monkeypatch.delenv("TOOL_ADDITIONAL_ALLOWED_PROXY_URLS", raising=False)

    with pytest.raises(ToolExecutionError, match="not operator-approved"):
        await _proxy_worker().scrape(task)


@pytest.mark.asyncio
async def test_tool_invocation_success(tmp_path: Path) -> None:
    script = _write_helper(
        tmp_path,
        """
        import json

        print(json.dumps({"ok": True, "value": 42}))
        """,
    )

    result = await _worker().scrape(_task(script))

    assert result.data == {"records": [{"ok": True, "value": 42}]}
    assert result.metadata["tool_exit_code"] == 0
    assert result.metadata["tool_binary"] == Path(sys.executable).name
    assert result.metadata["stdout_bytes"] > 0


@pytest.mark.asyncio
async def test_configured_nonzero_exit_code_is_allowed(tmp_path: Path) -> None:
    script = _write_helper(
        tmp_path,
        """
        import json
        import sys

        print(json.dumps({"exit": int(sys.argv[1])}))
        raise SystemExit(int(sys.argv[1]))
        """,
    )
    worker = _worker()
    worker.allowed_exit_codes = frozenset({0, 7})

    result = await worker.scrape(_task(script, arguments=["7"]))

    assert result.data["records"] == [{"exit": 7}]
    assert result.metadata["tool_exit_code"] == 7


@pytest.mark.asyncio
async def test_nonallowed_exit_code_raises_execution_error(tmp_path: Path) -> None:
    script = _write_helper(
        tmp_path,
        """
        import sys

        print("deliberate failure", file=sys.stderr)
        raise SystemExit(9)
        """,
    )
    worker = _worker()
    worker.retryable_exit_codes = frozenset({9})

    with pytest.raises(ToolExecutionError, match=r"exited 9: deliberate failure") as exc_info:
        await worker.scrape(_task(script))

    assert exc_info.value.retryable is True


@pytest.mark.asyncio
async def test_failure_output_redacts_task_proxy_url(tmp_path: Path) -> None:
    script = _write_helper(
        tmp_path,
        """
        import sys

        print(sys.argv[1], file=sys.stderr)
        raise SystemExit(2)
        """,
    )
    proxy = "http://alice:secret@proxy.test:8080"
    task = _task(script, arguments=[proxy])
    task.payload["proxy_url"] = proxy
    worker = _worker()

    with pytest.raises(ToolExecutionError) as exc_info:
        await worker.scrape(task)

    assert proxy not in str(exc_info.value)
    assert "<redacted-proxy-url>" in str(exc_info.value)
    artifacts = await worker.collect_failure_artifacts(task, exc_info.value)
    assert len(artifacts) == 1
    assert proxy.encode() not in artifacts[0].content
    assert b"<redacted-proxy-url>" in artifacts[0].content


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "posix", reason="process-group assertions require POSIX")
async def test_timeout_terminates_the_child_process_group(tmp_path: Path) -> None:
    heartbeat = tmp_path / "child-heartbeat"
    pid_file = tmp_path / "child.pid"
    script = _write_helper(
        tmp_path,
        """
        import pathlib
        import subprocess
        import sys
        import time

        heartbeat = pathlib.Path(sys.argv[1])
        pid_file = pathlib.Path(sys.argv[2])
        child_code = (
            "import pathlib,sys,time\\n"
            "path = pathlib.Path(sys.argv[1])\\n"
            "while True:\\n"
            "    with path.open('ab') as handle:\\n"
            "        handle.write(b'x')\\n"
            "    time.sleep(0.02)\\n"
        )
        child = subprocess.Popen([sys.executable, "-c", child_code, str(heartbeat)])
        pid_file.write_text(str(child.pid), encoding="utf-8")
        time.sleep(60)
        """,
        name="process_tree.py",
    )
    worker = _worker()
    worker.timeout_seconds = 0.6
    worker.termination_grace_seconds = 0.1

    with pytest.raises(ToolTimeoutError):
        await worker.scrape(_task(script, arguments=[str(heartbeat), str(pid_file)]))

    assert pid_file.is_file()
    child_pid = int(pid_file.read_text(encoding="utf-8"))
    try:
        await asyncio.sleep(0.1)
        assert heartbeat.is_file()
        stopped_size = heartbeat.stat().st_size
        await asyncio.sleep(0.15)
        assert heartbeat.stat().st_size == stopped_size
    finally:
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            pass
        else:
            os.kill(child_pid, signal.SIGKILL)


@pytest.mark.asyncio
async def test_missing_binary_is_reported(tmp_path: Path) -> None:
    script = _write_helper(tmp_path, "print('{}')")
    missing_binary = tmp_path / "definitely-not-a-binary"

    with pytest.raises(ToolExecutionError, match=r"binary not found"):
        await _worker(binary_path=str(missing_binary)).scrape(_task(script))


@pytest.mark.asyncio
async def test_output_over_limit_is_rejected(tmp_path: Path) -> None:
    script = _write_helper(
        tmp_path,
        """
        import sys

        sys.stdout.write("x" * 256)
        """,
    )
    worker = _worker()
    worker.max_stdout_bytes = 32

    with pytest.raises(ToolOutputLimitError, match="output exceeded configured limit"):
        await worker.scrape(_task(script))


def test_json_lines_parser_accepts_blank_lines_and_reports_bad_line() -> None:
    assert parse_json_lines(b'\n{"first": 1}\n["second"]\n') == [
        {"first": 1},
        ["second"],
    ]

    with pytest.raises(ToolOutputError, match=r"invalid JSONL on line 2"):
        parse_json_lines(b'{"valid": true}\nnot-json\n')


@pytest.mark.parametrize("constant", [b"NaN", b"Infinity", b"-Infinity"])
def test_json_lines_parser_rejects_non_finite_numbers(constant: bytes) -> None:
    with pytest.raises(ToolOutputError, match="non-finite number"):
        parse_json_lines(b'{"value":' + constant + b"}\n")


def test_argv_credentials_are_redacted() -> None:
    redacted = PythonToolWorker._redacted_argv(
        [
            "tool",
            "--password",
            "hunter2",
            "--api-key=top-secret",
            "--proxy",
            "socks5://alice:secret@proxy.test:1080",
            "https://bob:password@example.test/private",
            "visible",
        ]
    )

    assert redacted == [
        "tool",
        "--password",
        "<redacted>",
        "--api-key=<redacted>",
        "--proxy",
        "<redacted>",
        "https://<redacted>@example.test/private",
        "visible",
    ]
    assert "hunter2" not in " ".join(redacted)
    assert "top-secret" not in " ".join(redacted)
    assert "bob:password" not in " ".join(redacted)


@pytest.mark.asyncio
async def test_arguments_are_not_interpreted_by_a_shell(tmp_path: Path) -> None:
    marker = tmp_path / "shell-injection-ran"
    injected_argument = f"; touch {marker} #"
    script = _write_helper(
        tmp_path,
        """
        import json
        import sys

        print(json.dumps({"argument": sys.argv[1]}))
        """,
    )

    result = await _worker().scrape(_task(script, arguments=[injected_argument]))

    assert result.data["records"] == [{"argument": injected_argument}]
    assert not marker.exists()
