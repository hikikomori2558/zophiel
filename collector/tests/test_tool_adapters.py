from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scraper_orchestration.core.contracts import DataSensitivity, ScrapeTask
from scraper_orchestration.core.tool_policy import policy_for_parser
from scraper_orchestration.parsers.amass_enum import AmassRecord, AmassWorker
from scraper_orchestration.parsers.bbot_scan import BbotRecord, BbotWorker
from scraper_orchestration.parsers.heavy_recon import (
    GowitnessRecord,
    GowitnessWorker,
    PhotonRecord,
    PhotonWorker,
    TruffleHogRecord,
    TruffleHogWorker,
)
from scraper_orchestration.parsers.ivre_query import IvreQueryWorker, IvreRecord
from scraper_orchestration.parsers.maigret_lookup import MaigretRecord, MaigretWorker
from scraper_orchestration.parsers.masscan_scan import MasscanRecord, MasscanWorker
from scraper_orchestration.parsers.nettacker_scan import NettackerRecord, NettackerWorker
from scraper_orchestration.parsers.nuclei_scan import NucleiRecord, NucleiWorker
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
from scraper_orchestration.parsers.registry import PARSER_REGISTRY, build_worker
from scraper_orchestration.parsers.sherlock_lookup import SherlockRecord, SherlockWorker
from scraper_orchestration.parsers.spiderfoot_scan import SpiderFootRecord, SpiderFootWorker
from scraper_orchestration.parsers.zgrab2_grab import ZGrab2Record, ZGrab2Worker
from scraper_orchestration.parsers.zmap_scan import ZMapRecord, ZMapWorker
from scraper_orchestration.tool_wrappers import amass_v5
from scraper_orchestration.worker.tool_base import (
    ToolInvocationWorker,
    ToolOutputError,
    parse_json_lines,
)


_TOOL_SPECS = {
    "sherlock_lookup": (SherlockWorker, SherlockRecord),
    "maigret_lookup": (MaigretWorker, MaigretRecord),
    "spiderfoot_scan": (SpiderFootWorker, SpiderFootRecord),
    "nuclei_scan": (NucleiWorker, NucleiRecord),
    "bbot_scan": (BbotWorker, BbotRecord),
    "amass_enum": (AmassWorker, AmassRecord),
    "nettacker_scan": (NettackerWorker, NettackerRecord),
    "zgrab2_grab": (ZGrab2Worker, ZGrab2Record),
    "masscan_scan": (MasscanWorker, MasscanRecord),
    "zmap_scan": (ZMapWorker, ZMapRecord),
    "ivre_query": (IvreQueryWorker, IvreRecord),
    "holehe_email_lookup": (HoleheWorker, HoleheRecord),
    "ignorant_phone_lookup": (IgnorantWorker, IgnorantRecord),
    "toutatis_instagram_lookup": (ToutatisWorker, ToutatisRecord),
    "favfreak_favicon_scan": (FavFreakWorker, FavFreakRecord),
    "photon_crawl": (PhotonWorker, PhotonRecord),
    "gowitness_capture": (GowitnessWorker, GowitnessRecord),
    "trufflehog_repository_scan": (TruffleHogWorker, TruffleHogRecord),
}


def test_registry_proxy_requirements_match_tool_policies() -> None:
    for parser_type, (worker_cls, _) in _TOOL_SPECS.items():
        assert worker_cls.proxy_required is policy_for_parser(parser_type).proxy_required


def test_native_media_types_and_sensitive_recon_classification_are_explicit() -> None:
    native_media_types = {
        "sherlock_lookup": "text/csv",
        "maigret_lookup": "application/x-ndjson",
        "bbot_scan": "application/x-ndjson",
        "amass_enum": "text/plain",
        "nuclei_scan": "application/x-ndjson",
        "zgrab2_grab": "application/x-ndjson",
        "masscan_scan": "application/x-ndjson",
        "zmap_scan": "application/x-ndjson",
        "ivre_query": "application/x-ndjson",
        "gowitness_capture": "application/x-ndjson",
        "trufflehog_repository_scan": "application/x-ndjson",
    }
    for parser_type, media_type in native_media_types.items():
        worker_cls, _ = _TOOL_SPECS[parser_type]
        assert worker_cls.source_media_type == media_type

    for parser_type, (worker_cls, _) in _TOOL_SPECS.items():
        if parser_type != "favfreak_favicon_scan":
            assert worker_cls.result_sensitivity is DataSensitivity.RESTRICTED


def _task(
    parser_type: str,
    payload: dict[str, Any],
    *,
    target_url: str = "https://example.com/",
) -> ScrapeTask:
    return ScrapeTask(
        task_id=f"{parser_type}-task",
        target_url=target_url,
        parser_type=parser_type,
        payload=payload,
    )


def _worker(
    parser_type: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> ToolInvocationWorker:
    worker_cls, result_model = _TOOL_SPECS[parser_type]
    worker = worker_cls(
        parser_type,
        object(),  # type: ignore[arg-type]
        result_model=result_model,
        max_retries=0,
        binary_path=f"/opt/tools/{parser_type}",
    )
    monkeypatch.setattr(worker, "task_workdir", lambda: tmp_path)
    return worker


def test_acquisition_parameters_are_allowlisted_and_exclude_routing_secrets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = _worker("nuclei_scan", tmp_path, monkeypatch)
    task = _task(
        "nuclei_scan",
        {
            "tags": ["cve"],
            "template_ids": ["reviewed-id"],
            "proxy_url": "http://user:secret@proxy.test:8080",
            "ignored_arbitrary_field": "must-not-affect-identity",
        },
    )

    assert worker.acquisition_parameters(task) == {
        "tags": ["cve"],
        "template_ids": ["reviewed-id"],
    }


def test_sherlock_csv_command_and_parser(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = _worker("sherlock_lookup", tmp_path, monkeypatch)
    proxy = "socks5://alice:secret@proxy.test:1080"
    task = _task(
        "sherlock_lookup",
        {
            "username": "alice",
            "sites": ["GitHub", "GitLab"],
            "request_timeout_seconds": 15,
            "proxy_url": proxy,
        },
    )

    assert worker.build_command(task) == [
        "/opt/tools/sherlock_lookup",
        "alice",
        "--csv",
        "--folderoutput",
        str(tmp_path),
        "--print-found",
        "--no-color",
        "--local",
        "--timeout",
        "15",
        "--site",
        "GitHub",
        "--site",
        "GitLab",
        "--proxy",
        proxy,
    ]
    environment = worker.build_environment(task)
    assert environment["ALL_PROXY"] == proxy
    assert "HTTP_PROXY" not in environment
    assert "HTTPS_PROXY" not in environment

    (tmp_path / "alice.csv").write_text(
        "username,name,url_main,url_user,exists,http_status,response_time_s\n"
        'alice,"Site, Inc",https://site.test,https://site.test/alice,Claimed,200,0.25\n',
        encoding="utf-8",
    )
    parsed = worker.parse_output(task, b"human output", b"")

    assert parsed == {
        "input_username": "alice",
        "csv_rows": [
            {
                "username": "alice",
                "name": "Site, Inc",
                "url_main": "https://site.test",
                "url_user": "https://site.test/alice",
                "exists": "Claimed",
                "http_status": "200",
                "response_time_s": "0.25",
            }
        ],
    }


def test_maigret_ndjson_command_and_parser(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = _worker("maigret_lookup", tmp_path, monkeypatch)
    task = _task(
        "maigret_lookup",
        {
            "username": "bob",
            "sites": ["GitHub"],
            "top_sites": 250,
            "proxy_url": "http://proxy.test:8080",
        },
    )

    assert worker.build_command(task) == [
        "/opt/tools/maigret_lookup",
        "bob",
        "--json",
        "ndjson",
        "--folderoutput",
        str(tmp_path),
        "--no-autoupdate",
        "--no-color",
        "--no-progressbar",
        "--top-sites",
        "250",
        "--site",
        "GitHub",
        "--proxy",
        "http://proxy.test:8080",
    ]
    (tmp_path / "report_bob_ndjson.json").write_text(
        '{"sitename":"GitHub","url_user":"https://github.com/bob"}\n'
        '{"sitename":"GitLab","url_user":"https://gitlab.com/bob"}\n',
        encoding="utf-8",
    )

    parsed = worker.parse_output(task, b"", b"")

    assert parsed["input_username"] == "bob"
    assert len(parsed["ndjson_records"]) == 2
    assert parsed["ndjson_records"][0]["sitename"] == "GitHub"


def test_nettacker_file_command_and_parser(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = _worker("nettacker_scan", tmp_path, monkeypatch)
    task = _task(
        "nettacker_scan",
        {
            "target": "example.com",
            "modules": ["status_scan", "web_technologies_scan"],
            "request_timeout_seconds": 7,
            "threads": 4,
            "parallel_modules": 2,
            "proxy_url": "socks5://proxy.test:1080",
        },
    )
    report = tmp_path / "nettacker-results.json"

    assert worker.build_command(task) == [
        "/opt/tools/nettacker_scan",
        "--targets",
        "example.com",
        "--output",
        str(report),
        "--timeout",
        "7",
        "--thread-per-host",
        "4",
        "--parallel-module-scan",
        "2",
        "--modules",
        "status_scan,web_technologies_scan",
        "--socks-proxy",
        "socks5://proxy.test:1080",
    ]
    report.write_text(
        json.dumps([{"target": "example.com", "module_name": "status_scan"}]),
        encoding="utf-8",
    )

    parsed = worker.parse_output(task, b"human output", b"")

    assert parsed == {
        "report": [{"target": "example.com", "module_name": "status_scan"}]
    }


def test_nettacker_minimal_payload_uses_confirmed_default_module(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = _worker("nettacker_scan", tmp_path, monkeypatch)
    task = _task("nettacker_scan", {"target": "example.com"})

    command = worker.build_command(task)

    assert "--profile" not in command
    assert command[-2:] == ["--modules", "status_scan"]


def test_spiderfoot_json_array_command_and_parser(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = _worker("spiderfoot_scan", tmp_path, monkeypatch)
    task = _task(
        "spiderfoot_scan",
        {
            "target": "example.com",
            "modules": ["sfp_dnsresolve"],
            "event_types": ["DOMAIN_NAME"],
            "max_threads": 4,
            "proxy_url": "http://proxy.test:8080",
        },
    )

    assert worker.build_command(task) == [
        "/opt/tools/spiderfoot_scan",
        "-m",
        "scraper_orchestration.tool_wrappers.spiderfoot",
        "-q",
        "-s",
        "example.com",
        "-o",
        "json",
        "-max-threads",
        "4",
        "-m",
        "sfp_dnsresolve",
        "-t",
        "DOMAIN_NAME",
        "-f",
    ]
    environment = worker.build_environment(task)
    assert environment["TOOL_TASK_PROXY_URL"] == "http://proxy.test:8080"

    parsed = worker.parse_output(
        task,
        b'[{"type":"Domain Name","data":"www.example.com"}]',
        b"",
    )
    assert parsed == {
        "events": [{"type": "Domain Name", "data": "www.example.com"}],
    }


def test_amass_wrapper_command_and_jsonl_parser(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AMASS_BINARY_PATH", "/opt/amass/amass")
    worker = _worker("amass_enum", tmp_path, monkeypatch)
    task = _task(
        "amass_enum",
        {
            "domain": "Example.COM",
            "active": True,
            "idle_timeout_minutes": 12,
            "proxy_url": "http://proxy.test:8080",
        },
    )

    assert worker.build_command(task) == [
        "/opt/tools/amass_enum",
        "-m",
        "scraper_orchestration.tool_wrappers.amass_v5",
        "--amass-binary",
        "/opt/amass/amass",
        "--domain",
        "example.com",
        "--workdir",
        str(tmp_path),
        "--idle-timeout-minutes",
        "12",
        "--active",
    ]
    environment = worker.build_environment(task)
    assert environment["HTTP_PROXY"] == "http://proxy.test:8080"
    assert environment["HTTPS_PROXY"] == "http://proxy.test:8080"

    parsed = worker.parse_output(
        task,
        b'{"name":"api.example.com"}\n{"ignored":true}\n'
        b'{"name":"www.example.com"}\n',
        b"",
    )
    assert parsed == {
        "input_domain": "example.com",
        "records": [
            {"name": "api.example.com"},
            {"ignored": True},
            {"name": "www.example.com"},
        ],
    }


def test_amass_text_wrapper_structurally_wraps_subs_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    class FakeEngine:
        def terminate(self) -> None:
            return None

        def wait(self, timeout: float | None = None) -> int:
            return 0

    def fake_run(command: list[str], **kwargs: Any) -> SimpleNamespace:
        if command[1] == "subs":
            result_path = Path(command[command.index("-o") + 1])
            result_path.write_text(
                "\napi.example.com\nwww.example.com\n",
                encoding="utf-8",
            )
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(amass_v5.subprocess, "Popen", lambda *args, **kwargs: FakeEngine())
    monkeypatch.setattr(amass_v5.subprocess, "run", fake_run)
    monkeypatch.setattr(amass_v5, "_wait_for_engine", lambda process: None)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "amass_v5",
            "--amass-binary",
            "/opt/amass/amass",
            "--domain",
            "example.com",
            "--workdir",
            str(tmp_path),
        ],
    )

    assert amass_v5.main() == 0
    assert parse_json_lines(capsys.readouterr().out.encode()) == [
        {"name": "api.example.com"},
        {"name": "www.example.com"},
    ]


def test_nuclei_jsonl_command_and_parser(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = _worker("nuclei_scan", tmp_path, monkeypatch)
    task = _task(
        "nuclei_scan",
        {
            "tags": ["cve", "misconfig"],
            "severities": ["high", "critical"],
            "template_ids": ["template-one"],
            "proxy_url": "http://proxy.test:8080",
        },
        target_url="https://example.com/app",
    )

    assert worker.build_command(task) == [
        "/opt/tools/nuclei_scan",
        "-target",
        "https://example.com/app",
        "-jsonl",
        "-silent",
        "-no-stdin",
        "-omit-raw",
        "-omit-template",
        "-disable-update-check",
        "-type",
        "http",
        "-templates",
        "/opt/nuclei-templates",
        "-tags",
        "cve,misconfig",
        "-severity",
        "high,critical",
        "-id",
        "template-one",
        "-proxy",
        "http://proxy.test:8080",
        "-proxy-internal",
    ]
    parsed = worker.parse_output(
        task,
        b'{"template-id":"one","matched-at":"https://example.com/app"}\n',
        b"",
    )
    assert parsed == {
        "records": [
            {"template-id": "one", "matched-at": "https://example.com/app"}
        ]
    }


def test_bbot_jsonl_command_and_parser(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = _worker("bbot_scan", tmp_path, monkeypatch)
    task = _task(
        "bbot_scan",
        {
            "target": "example.com",
            "preset": "web",
            "passive_only": False,
            "modules": ["httpx", "wayback"],
            "proxy_url": "https://proxy.test:8443",
        },
    )

    assert worker.build_command(task) == [
        "/opt/tools/bbot_scan",
        "--targets",
        "example.com",
        "--preset",
        "web",
        "--silent",
        "--yes",
        "--json",
        "--no-deps",
        "--output-dir",
        str(tmp_path),
        "--exclude-output-modules",
        "csv",
        "txt",
        "--modules",
        "httpx",
        "wayback",
        "--proxy",
        "https://proxy.test:8443",
    ]
    parsed = worker.parse_output(
        task,
        b'{"type":"DNS_NAME","data":"www.example.com"}\n',
        b"",
    )
    assert parsed == {
        "events": [{"type": "DNS_NAME", "data": "www.example.com"}]
    }


def test_zgrab2_command_stdin_and_parser(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = _worker("zgrab2_grab", tmp_path, monkeypatch)
    task = _task(
        "zgrab2_grab",
        {
            "source_scan_task_id": "masscan-task",
            "service": {"host": "192.0.2.10", "port": 443, "protocol": "http"},
            "use_https": True,
            "proxy_url": "http://ignored-proxy.test:8080",
        },
        target_url="http://192.0.2.10/",
    )

    assert worker.build_command(task) == [
        "/opt/tools/zgrab2_grab",
        "--output-file=-",
        "--log-file=/dev/null",
        "--metadata-file=/dev/null",
        "--status-updates-file=/dev/null",
        "--flush",
        "http",
        "--port",
        "443",
        "--use-https",
    ]
    assert worker.build_stdin(task) == b"192.0.2.10\n"
    parsed = worker.parse_output(
        task,
        b'{"ip":"192.0.2.10","data":{"http":{"status":"success"}}}\n',
        b"",
    )
    assert len(parsed["records"]) == 1
    assert parsed["service"] == {"host": "192.0.2.10", "port": 443, "protocol": "http"}


def test_masscan_ndjson_command_and_parser(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = _worker("masscan_scan", tmp_path, monkeypatch)
    task = _task(
        "masscan_scan",
        {
            "cidr": "192.0.2.1/24",
            "ports": [80, "443", "8000-8002"],
            "rate": 321,
            "proxy_url": "http://ignored-proxy.test:8080",
        },
        target_url="http://192.0.2.1/",
    )

    assert worker.build_command(task) == [
        "/opt/tools/masscan_scan",
        "192.0.2.0/24",
        "--ports",
        "80,443,8000-8002",
        "--rate",
        "321",
        "--output-format",
        "ndjson",
        "--output-file",
        "-",
        "--output-flush",
    ]
    parsed = worker.parse_output(
        task,
        b'{"ip":"192.0.2.10","port":443,"rec_type":"status"}\n',
        b"",
    )
    assert len(parsed["observations"]) == 1


def test_zmap_ndjson_command_and_parser(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = _worker("zmap_scan", tmp_path, monkeypatch)
    task = _task(
        "zmap_scan",
        {
            "cidr": "198.51.100.4/24",
            "port": 8443,
            "rate": 456,
            "cooldown_seconds": 9,
            "proxy_url": "http://ignored-proxy.test:8080",
        },
        target_url="http://198.51.100.4/",
    )

    assert worker.build_command(task) == [
        "/opt/tools/zmap_scan",
        "--probe-module=tcp_synscan",
        "--target-port=8443",
        "--output-module=json",
        "--output-file=-",
        "--output-filter=success = 1 && repeat = 0",
        "--rate=456",
        "--cooldown-time=9",
        "198.51.100.0/24",
    ]
    parsed = worker.parse_output(
        task,
        b'{"saddr":"198.51.100.10","success":true,"repeat":false}\n',
        b"",
    )
    assert len(parsed["observations"]) == 1
    assert parsed["port"] == 8443


def test_raw_tool_operator_caps_and_blocklists_are_enforced(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TOOL_MAX_RATE", "100")
    monkeypatch.setenv("MASSCAN_EXCLUDE_FILE", "/etc/masscan/exclude.conf")
    monkeypatch.setenv("ZMAP_BLOCKLIST_FILE", "/etc/zmap/blocklist.conf")
    monkeypatch.setenv("ZGRAB2_BLOCKLIST_FILE", "/etc/zgrab2/blocklist.conf")

    masscan = _worker("masscan_scan", tmp_path, monkeypatch)
    masscan_task = _task(
        "masscan_scan",
        {"cidr": "192.0.2.0/24", "ports": [443]},
        target_url="http://192.0.2.1/",
    )
    masscan_command = masscan.build_command(masscan_task)
    assert masscan_command[masscan_command.index("--rate") + 1] == "100"
    assert masscan_command[-2:] == ["--excludefile", "/etc/masscan/exclude.conf"]

    excessive_rate_task = masscan_task.model_copy(
        update={"payload": {**masscan_task.payload, "rate": 101}}
    )
    with pytest.raises(ToolOutputError, match="exceeds operator cap"):
        masscan.build_command(excessive_rate_task)

    zmap = _worker("zmap_scan", tmp_path, monkeypatch)
    zmap_command = zmap.build_command(
        _task(
            "zmap_scan",
            {"cidr": "198.51.100.0/24"},
            target_url="http://198.51.100.1/",
        )
    )
    assert "--rate=100" in zmap_command
    assert "--blocklist-file=/etc/zmap/blocklist.conf" in zmap_command

    zgrab2 = _worker("zgrab2_grab", tmp_path, monkeypatch)
    zgrab2_command = zgrab2.build_command(
        _task(
            "zgrab2_grab",
            {
                "source_scan_task_id": "masscan-task",
                "service": {"host": "192.0.2.10", "port": 443, "protocol": "http"},
            },
            target_url="http://192.0.2.10/",
        )
    )
    assert ["--blocklist-file", "/etc/zgrab2/blocklist.conf"] == zgrab2_command[6:8]


def test_ivre_read_only_jsonl_command_and_parser(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = _worker("ivre_query", tmp_path, monkeypatch)
    task = _task(
        "ivre_query",
        {
            "query": "view",
            "host": "192.0.2.10",
            "service": "https",
            "port": 443,
            "limit": 25,
        },
    )

    assert worker.build_command(task) == [
        "/opt/tools/ivre_query",
        "view",
        "--json",
        "--no-screenshots",
        "--limit",
        "25",
        "--host",
        "192.0.2.10",
        "--service",
        "https",
        "--port",
        "443",
    ]
    parsed = worker.parse_output(
        task,
        b'{"addr":"192.0.2.10","ports":[{"port":443}]}\n',
        b"",
    )
    assert parsed["query_mode"] == "view"
    assert len(parsed["records"]) == 1
    metadata = worker.result_metadata(task)
    assert metadata["authoritative_source"] is False
    assert metadata["source_derivation"] == "ivre_consolidated_view"


@pytest.mark.parametrize(
    ("parser_type", "payload", "expected_network_path"),
    [
        (
            "zgrab2_grab",
            {
                "source_scan_task_id": "source-task",
                "service": {"host": "192.0.2.10", "port": 80, "protocol": "http"},
                "proxy_url": "http://ignored.test:8080",
            },
            "direct_tcp",
        ),
        (
            "masscan_scan",
            {
                "cidr": "192.0.2.0/24",
                "ports": [80],
                "proxy_url": "http://ignored.test:8080",
            },
            "raw_direct",
        ),
        (
            "zmap_scan",
            {
                "cidr": "198.51.100.0/24",
                "port": 80,
                "proxy_url": "http://ignored.test:8080",
            },
            "raw_direct",
        ),
    ],
)
def test_direct_tools_never_inherit_or_emit_proxy_configuration(
    parser_type: str,
    payload: dict[str, Any],
    expected_network_path: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for variable in (
        "ALL_PROXY",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "all_proxy",
        "http_proxy",
        "https_proxy",
    ):
        monkeypatch.setenv(variable, "http://ambient-proxy.test:8080")
    worker = _worker(parser_type, tmp_path, monkeypatch)
    task = _task(parser_type, payload, target_url="http://192.0.2.1/")

    command = worker.build_command(task)
    environment = worker.build_environment(task)

    assert worker.network_path == expected_network_path
    assert all("proxy" not in argument.lower() for argument in command)
    for variable in (
        "ALL_PROXY",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "all_proxy",
        "http_proxy",
        "https_proxy",
    ):
        assert variable not in environment


def test_registry_contains_every_tool_adapter_with_matching_types() -> None:
    assert set(PARSER_REGISTRY) == {
        "company_profile",
        "regional_source",
        *_TOOL_SPECS,
    }

    for parser_type, (worker_cls, result_model) in _TOOL_SPECS.items():
        spec = PARSER_REGISTRY[parser_type]
        assert spec.parser_type == parser_type
        assert spec.worker_cls is worker_cls
        assert spec.result_model is result_model
        assert issubclass(spec.worker_cls, ToolInvocationWorker)


def test_registry_constructs_tool_workers_with_default_deny_authorizer() -> None:
    worker = build_worker(
        parser_type="masscan_scan",
        output_queue=object(),  # type: ignore[arg-type]
        max_retries=0,
    )

    assert isinstance(worker, ToolInvocationWorker)
    assert worker.target_authorizer is not None
    decision = worker.target_authorizer.authorize(
        _task(
            "masscan_scan",
            {"cidr": "192.0.2.0/24", "ports": [443]},
            target_url="http://192.0.2.1/",
        )
    )
    assert decision.allowed is False


@pytest.mark.parametrize(
    ("parser_type", "payload"),
    [
        ("sherlock_lookup", {"username": "--version"}),
        ("maigret_lookup", {"username": "-h"}),
        ("bbot_scan", {"target": "example.com", "modules": ["--help"]}),
        ("ivre_query", {"host": "--init"}),
    ],
)
def test_payload_values_cannot_inject_tool_options(
    parser_type: str,
    payload: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = _worker(parser_type, tmp_path, monkeypatch)

    with pytest.raises(ToolOutputError, match="CLI option|invalid item"):
        worker.build_command(_task(parser_type, payload))
