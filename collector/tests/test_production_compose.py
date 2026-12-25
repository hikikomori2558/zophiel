from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]


def _docker_available() -> bool:
    try:
        subprocess.run(["docker", "info"], capture_output=True, timeout=10, check=True)
        return True
    except Exception:
        return False


@pytest.mark.skipif(shutil.which("docker") is None, reason="docker CLI is unavailable")
@pytest.mark.skipif(not _docker_available(), reason="docker не запущен")
def test_single_host_compose_keeps_data_plane_private_and_secrets_scoped() -> None:
    completed = subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            ".env.production.example",
            "-f",
            "docker-compose.production.yml",
            "config",
            "--format",
            "json",
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    config = json.loads(completed.stdout)
    services = config["services"]

    for name in (
        "redis",
        "camoufox-worker",
        "regional-source-worker",
        "frontier-scheduler",
    ):
        assert not services[name].get("ports"), name

    api_ports = services["control-api"]["ports"]
    assert len(api_ports) == 1
    assert api_ports[0]["host_ip"] == "127.0.0.1"
    assert api_ports[0]["published"] == "8090"
    assert config["networks"]["backplane"]["internal"] is True
    assert config["networks"]["backplane"]["enable_ipv6"] is False
    assert (
        config["networks"]["backplane"]["driver_opts"]
        ["com.docker.network.bridge.name"]
        == "br-intel-back"
    )
    assert config["networks"]["egress"]["external"] is True

    for name in ("control-api", "camoufox-worker", "regional-source-worker"):
        assert set(services[name]["networks"]) == {"backplane", "egress"}
        # Compose may omit an explicit zero from normalized JSON; zero is the
        # specified/default lower priority in either representation.
        assert services[name]["networks"]["backplane"].get("gw_priority", 0) == 0
        assert services[name]["networks"]["egress"]["gw_priority"] == 1

    compose_source = (ROOT / "docker-compose.production.yml").read_text()
    assert compose_source.count("gw_priority: 0") == 3
    assert compose_source.count("gw_priority: 1") == 3

    scheduler_environment = services["frontier-scheduler"]["environment"]
    assert "API_TOKEN" not in scheduler_environment
    assert "APPROVAL_SIGNING_KEY" not in scheduler_environment
    assert "PROXY_CORE_MANAGEMENT_TOKEN" not in scheduler_environment

    for name in ("camoufox-worker", "regional-source-worker"):
        environment = services[name]["environment"]
        assert "API_TOKEN" not in environment
        assert environment["HTTP_PROXY"] == ""
        assert environment["HTTPS_PROXY"] == ""
        assert environment["ALL_PROXY"] == ""
        assert environment["TOOL_HTTP_PROXY_URL"].startswith("http://")
        assert environment["WORKER_REQUIRE_PROXY_READY"] == "true"
        assert int(environment["REDIS_OUTPUT_MAXLEN"]) > 0

    camoufox_dockerfile = (ROOT / "docker" / "camoufox-worker.Dockerfile").read_text()
    regional_dockerfile = (ROOT / "docker" / "regional-worker.Dockerfile").read_text()
    assert "useradd --uid 10001" in camoufox_dockerfile
    assert "useradd --uid 10001" in regional_dockerfile
