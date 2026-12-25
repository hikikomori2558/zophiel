from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from scraper_orchestration.core.contracts import DataSensitivity, ScrapeTask
from scraper_orchestration.parsers.heavy_recon import (
    GowitnessRecord,
    GowitnessWorker,
    PhotonRecord,
    PhotonWorker,
    TruffleHogRecord,
    TruffleHogWorker,
)
from scraper_orchestration.parsers.osint_lookups import (
    FavFreakRecord,
    FavFreakWorker,
    HoleheRecord,
    HoleheWorker,
    IgnorantRecord,
    IgnorantWorker,
    ToutatisRecord,
    ToutatisWorker,
)
from scraper_orchestration.tool_wrappers import toutatis_json
from scraper_orchestration.worker.tool_base import ToolInvocationWorker, ToolOutputError


_SPECS = {
    "holehe_email_lookup": (HoleheWorker, HoleheRecord),
    "ignorant_phone_lookup": (IgnorantWorker, IgnorantRecord),
    "toutatis_instagram_lookup": (ToutatisWorker, ToutatisRecord),
    "favfreak_favicon_scan": (FavFreakWorker, FavFreakRecord),
    "photon_crawl": (PhotonWorker, PhotonRecord),
    "gowitness_capture": (GowitnessWorker, GowitnessRecord),
    "trufflehog_repository_scan": (TruffleHogWorker, TruffleHogRecord),
}


def _task(
    parser_type: str,
    payload: dict[str, Any],
    *,
    target_url: str = "https://example.test/",
) -> ScrapeTask:
    return ScrapeTask(
        task_id=f"{parser_type}-task",
        parser_type=parser_type,
        target_url=target_url,
        payload=payload,
    )


def _worker(
    parser_type: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> ToolInvocationWorker:
    worker_cls, result_model = _SPECS[parser_type]
    worker = worker_cls(
        parser_type,
        object(),  # type: ignore[arg-type]
        result_model=result_model,
        max_retries=0,
        binary_path="/opt/test-tool",
    )
    monkeypatch.setattr(worker, "task_workdir", lambda: tmp_path)
    return worker


def test_micro_worker_argv_is_exact_and_toutatis_uses_only_secret_file_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proxy = "http://proxy.test:8080"

    holehe = _worker("holehe_email_lookup", tmp_path, monkeypatch)
    holehe_task = _task(
        "holehe_email_lookup",
        {
            "email": "alice@example.test",
            "request_timeout_seconds": 60,
            "proxy_url": proxy,
        },
    )
    assert holehe.build_command(holehe_task) == [
        "/opt/test-tool",
        "-m",
        "scraper_orchestration.tool_wrappers.holehe_json",
        "alice@example.test",
        "--timeout",
        "60",
    ]

    ignorant = _worker("ignorant_phone_lookup", tmp_path, monkeypatch)
    ignorant_task = _task(
        "ignorant_phone_lookup",
        {
            "country_code": "44",
            "phone": "77001234567",
            "request_timeout_seconds": 1,
            "proxy_url": proxy,
        },
    )
    assert ignorant.build_command(ignorant_task) == [
        "/opt/test-tool",
        "-m",
        "scraper_orchestration.tool_wrappers.ignorant_json",
        "44",
        "77001234567",
        "--timeout",
        "1",
    ]

    session_file = tmp_path / "instagram-session"
    live_secret = "live-session-value-that-must-not-enter-argv"
    session_file.write_text(live_secret, encoding="utf-8")
    monkeypatch.setenv("TOUTATIS_SESSION_FILE", str(session_file))
    monkeypatch.setenv("TOUTATIS_SESSION_ID", live_secret)
    toutatis = _worker("toutatis_instagram_lookup", tmp_path, monkeypatch)
    toutatis_task = _task(
        "toutatis_instagram_lookup",
        {
            "username": "alice",
            "session_id": live_secret,
            "proxy_url": proxy,
        },
    )
    toutatis_command = toutatis.build_command(toutatis_task)
    assert toutatis_command == [
        "/opt/test-tool",
        "-m",
        "scraper_orchestration.tool_wrappers.toutatis_json",
        "--session-file",
        str(session_file),
        "--timeout",
        "30",
        "--username",
        "alice",
    ]
    assert live_secret not in toutatis_command
    toutatis_environment = toutatis.build_environment(toutatis_task)
    assert toutatis_environment["TOUTATIS_SESSION_FILE"] == str(session_file)
    assert live_secret not in toutatis_environment.values()

    favfreak = _worker("favfreak_favicon_scan", tmp_path, monkeypatch)
    favfreak_task = _task(
        "favfreak_favicon_scan",
        {"request_timeout_seconds": 60, "proxy_url": proxy},
    )
    assert favfreak.build_command(favfreak_task) == [
        "/opt/test-tool",
        "-m",
        "scraper_orchestration.tool_wrappers.favfreak_json",
        "--url",
        "https://example.test/",
        "--output",
        str(tmp_path / "favicon.bin"),
        "--timeout",
        "60",
    ]


def test_photon_argv_is_exact_at_reviewed_upper_bounds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PHOTON_SCRIPT_PATH", "/opt/photon/photon.py")
    worker = _worker("photon_crawl", tmp_path, monkeypatch)
    task = _task(
        "photon_crawl",
        {
            "crawl_level": 3,
            "threads": 10,
            "delay_seconds": 10,
            "request_timeout_seconds": 60,
            "proxy_url": "http://proxy.test:8080",
        },
    )

    assert worker.build_command(task) == [
        "/opt/test-tool",
        "/opt/photon/photon.py",
        "--url",
        "https://example.test/",
        "--export",
        "json",
        "--output",
        str(tmp_path / "photon-output"),
        "--level",
        "3",
        "--threads",
        "10",
        "--delay",
        "10",
        "--timeout",
        "60",
    ]


def test_gowitness_argv_is_exact_and_proxy_is_explicit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = _worker("gowitness_capture", tmp_path, monkeypatch)
    task = _task(
        "gowitness_capture",
        {
            "page_timeout_seconds": 180,
            "delay_seconds": 20,
            "proxy_url": "http://proxy.test:8080",
        },
    )

    assert worker.build_command(task) == [
        "/opt/test-tool",
        "--quiet",
        "scan",
        "single",
        "--url",
        "https://example.test/",
        "--threads",
        "1",
        "--timeout",
        "180",
        "--delay",
        "20",
        "--screenshot-path",
        str(tmp_path / "screenshots"),
        "--write-jsonl",
        "--write-jsonl-file",
        str(tmp_path / "gowitness.jsonl"),
        "--skip-html",
        "--skip-network-logs",
        "--chrome-proxy",
        "http://proxy.test:8080",
    ]


def test_trufflehog_argv_is_exact_and_verification_is_disabled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = _worker("trufflehog_repository_scan", tmp_path, monkeypatch)
    task = _task(
        "trufflehog_repository_scan",
        {
            "concurrency": 8,
            "max_depth": 10_000,
            "proxy_url": "http://proxy.test:8080",
        },
        target_url="https://git.example.test/org/repo.git",
    )

    command = worker.build_command(task)
    assert command == [
        "/opt/test-tool",
        "--json",
        "--no-color",
        "--no-update",
        "--no-verification",
        "--concurrency",
        "8",
        "git",
        "https://git.example.test/org/repo.git",
        "--max-depth",
        "10000",
    ]
    assert command.count("--no-verification") == 1


@pytest.mark.parametrize("parser_type", sorted(_SPECS))
def test_new_workers_pass_only_the_selected_http_proxy_environment(
    parser_type: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    selected_proxy = "http://selected-proxy.test:8080"
    monkeypatch.setenv("HTTP_PROXY", "http://ambient-proxy.test:9999")
    monkeypatch.setenv("HTTPS_PROXY", "http://ambient-proxy.test:9999")
    monkeypatch.setenv("ALL_PROXY", "socks5://ambient-proxy.test:1080")
    monkeypatch.setenv("http_proxy", "http://ambient-lower.test:9999")
    worker = _worker(parser_type, tmp_path, monkeypatch)
    task = _task(parser_type, {"proxy_url": selected_proxy})

    environment = worker.build_environment(task)

    assert environment["HTTP_PROXY"] == selected_proxy
    assert environment["HTTPS_PROXY"] == selected_proxy
    assert environment["ALL_PROXY"] == selected_proxy
    assert "http_proxy" not in environment
    assert "https_proxy" not in environment
    assert "all_proxy" not in environment


@pytest.mark.parametrize(
    ("parser_type", "payload", "error"),
    [
        (
            "holehe_email_lookup",
            {"email": "alice@example.test", "request_timeout_seconds": 61},
            "must be between 1 and 60",
        ),
        (
            "ignorant_phone_lookup",
            {"country_code": "44", "phone": "77001234567", "request_timeout_seconds": 0},
            "must be between 1 and 60",
        ),
        (
            "toutatis_instagram_lookup",
            {"username": "x" * 129},
            "too long",
        ),
        (
            "favfreak_favicon_scan",
            {"request_timeout_seconds": 0},
            "must be between 1 and 60",
        ),
        (
            "photon_crawl",
            {"crawl_level": 4},
            "must be between 1 and 3",
        ),
        (
            "gowitness_capture",
            {"page_timeout_seconds": 181},
            "must be between 5 and 180",
        ),
        (
            "trufflehog_repository_scan",
            {"concurrency": 9},
            "must be between 1 and 8",
        ),
    ],
)
def test_new_worker_payload_bounds_are_fail_closed(
    parser_type: str,
    payload: dict[str, Any],
    error: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TOUTATIS_SESSION_FILE", str(tmp_path / "session"))
    worker = _worker(parser_type, tmp_path, monkeypatch)
    task = _task(parser_type, payload)

    with pytest.raises(ToolOutputError, match=error):
        worker.build_command(task)


@pytest.mark.parametrize(
    "parser_type",
    [
        "holehe_email_lookup",
        "ignorant_phone_lookup",
        "toutatis_instagram_lookup",
        "favfreak_favicon_scan",
    ],
)
def test_json_wrapper_workers_reject_non_object_output(
    parser_type: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = _worker(parser_type, tmp_path, monkeypatch)

    with pytest.raises(ToolOutputError, match="wrapper output must be one JSON object"):
        worker.parse_output(_task(parser_type, {}), b"[]", b"")


@pytest.mark.asyncio
async def test_photon_parses_native_export_and_collects_only_present_artifacts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output_dir = tmp_path / "photon-output"
    output_dir.mkdir()
    exported = {"internal": ["https://example.test/a"], "keys": ["native-key-name"]}
    (output_dir / "exported.json").write_text(json.dumps(exported), encoding="utf-8")
    (output_dir / "internal.txt").write_text("https://example.test/a\n", encoding="utf-8")
    worker = _worker("photon_crawl", tmp_path, monkeypatch)
    task = _task("photon_crawl", {})

    parsed = worker.parse_output(task, b"ignored stdout", b"")
    payloads = await worker.collect_success_artifacts(task, parsed, b"", b"")

    assert parsed == exported
    assert [payload.kind for payload in payloads] == [
        "photon_exported_json",
        "photon_internal",
    ]
    assert json.loads(payloads[0].content) == exported
    assert payloads[1].content == b"https://example.test/a\n"
    assert worker.result_sensitivity is DataSensitivity.RESTRICTED
    assert all(
        payload.sensitivity is DataSensitivity.RESTRICTED for payload in payloads
    )


@pytest.mark.asyncio
async def test_gowitness_parses_jsonl_and_collects_report_and_image_artifacts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report = tmp_path / "gowitness.jsonl"
    report.write_text(
        '{"url":"https://example.test/","status_code":200}\n\n'
        '{"url":"https://example.test/login","status_code":302}\n',
        encoding="utf-8",
    )
    screenshots = tmp_path / "screenshots"
    screenshots.mkdir()
    (screenshots / "a.png").write_bytes(b"png-source")
    (screenshots / "b.jpg").write_bytes(b"jpeg-source")
    (screenshots / "ignored.txt").write_text("not an image", encoding="utf-8")
    worker = _worker("gowitness_capture", tmp_path, monkeypatch)
    task = _task("gowitness_capture", {})

    parsed = worker.parse_output(task, b"", b"")
    payloads = await worker.collect_success_artifacts(task, parsed, b"", b"")

    assert parsed == {
        "records": [
            {"url": "https://example.test/", "status_code": 200},
            {"url": "https://example.test/login", "status_code": 302},
        ]
    }
    assert [payload.kind for payload in payloads] == [
        "gowitness_jsonl",
        "gowitness_screenshot_0",
        "gowitness_screenshot_1",
    ]
    assert [payload.content_type for payload in payloads] == [
        "application/x-ndjson",
        "image/png",
        "image/jpeg",
    ]
    assert payloads[1].content == b"png-source"
    assert payloads[2].content == b"jpeg-source"


def test_heavy_file_parsers_reject_malformed_source_outputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photon_output = tmp_path / "photon-output"
    photon_output.mkdir()
    (photon_output / "exported.json").write_text("[]", encoding="utf-8")
    photon = _worker("photon_crawl", tmp_path, monkeypatch)
    with pytest.raises(ToolOutputError, match="must contain one JSON object"):
        photon.parse_output(_task("photon_crawl", {}), b"", b"")

    (tmp_path / "gowitness.jsonl").write_text('{"valid":true}\nnot-json\n', encoding="utf-8")
    gowitness = _worker("gowitness_capture", tmp_path, monkeypatch)
    with pytest.raises(ToolOutputError, match="invalid gowitness JSONL on line 2"):
        gowitness.parse_output(_task("gowitness_capture", {}), b"", b"")


def test_trufflehog_recursively_redacts_raw_rawv2_and_other_secret_fields(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = _worker("trufflehog_repository_scan", tmp_path, monkeypatch)
    task = _task(
        "trufflehog_repository_scan",
        {},
        target_url="https://git.example.test/org/repo.git",
    )
    raw_v2 = {"token": "live-two", "metadata": {"format": "native"}}
    finding = {
        "DetectorName": "Fixture",
        "Raw": "live-one",
        "nested": {
            "RawV2": raw_v2,
            "items": [{"credential": "live-three"}, {"safe": "keep"}],
        },
        "password": "live-four",
    }

    parsed = worker.parse_output(task, (json.dumps(finding) + "\n").encode(), b"")

    redacted = parsed["findings"][0]
    assert parsed["verification_enabled"] is False
    assert redacted["Raw"] == "[REDACTED]"
    assert redacted["nested"]["RawV2"] == "[REDACTED]"
    assert redacted["nested"]["items"][0]["credential"] == "[REDACTED]"
    assert redacted["nested"]["items"][1]["safe"] == "keep"
    assert redacted["password"] == "[REDACTED]"

    path_hashes = {
        item["path"]: item["sha256"] for item in redacted["orchestration_redactions"]
    }
    assert set(path_hashes) == {
        "/Raw",
        "/nested/RawV2",
        "/nested/items/0/credential",
        "/password",
    }
    assert path_hashes["/Raw"] == hashlib.sha256(b"live-one").hexdigest()
    expected_raw_v2_hash = hashlib.sha256(
        json.dumps(raw_v2, sort_keys=True).encode("utf-8")
    ).hexdigest()
    assert path_hashes["/nested/RawV2"] == expected_raw_v2_hash
    serialized = json.dumps(parsed, sort_keys=True)
    for secret in ("live-one", "live-two", "live-three", "live-four"):
        assert secret not in serialized


@pytest.mark.asyncio
async def test_trufflehog_never_buffers_raw_failure_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = _worker("trufflehog_repository_scan", tmp_path, monkeypatch)
    task = _task("trufflehog_repository_scan", {})

    worker._remember_failure_output(
        task,
        b'{"Raw":"live-credential"}\n',
        b"failure containing live-credential",
    )

    assert await worker.collect_failure_artifacts(task, RuntimeError("failed")) == []


@pytest.mark.parametrize(
    ("stdout", "error"),
    [
        (b"not-json\n", "invalid TruffleHog JSONL on line 1"),
        (b"[]\n", "TruffleHog JSONL entries must be objects"),
    ],
)
def test_trufflehog_rejects_malformed_or_non_object_jsonl(
    stdout: bytes,
    error: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = _worker("trufflehog_repository_scan", tmp_path, monkeypatch)
    task = _task("trufflehog_repository_scan", {})

    with pytest.raises(ToolOutputError, match=error):
        worker.parse_output(task, stdout, b"")


def test_trufflehog_rejects_repository_url_credentials_at_contract_boundary() -> None:
    with pytest.raises(ValidationError, match="must not contain username or password"):
        _task(
            "trufflehog_repository_scan",
            {},
            target_url="https://alice:secret@git.example.test/org/repo.git",
        )


def test_toutatis_wrapper_rejects_placeholder_before_importing_tool_or_networking(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    session_file = tmp_path / "session"
    session_file.write_text("REPLACE_ME", encoding="utf-8")
    monkeypatch.delitem(sys.modules, "toutatis", raising=False)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "toutatis-json",
            "--username",
            "alice",
            "--session-file",
            str(session_file),
        ],
    )

    with pytest.raises(SystemExit) as exc_info:
        toutatis_json.main()

    assert exc_info.value.code == 2
    assert "still a placeholder" in capsys.readouterr().err
    assert "toutatis" not in sys.modules
