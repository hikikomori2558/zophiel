from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "deploy" / "scripts" / "validate_production_env.py"
SPEC = importlib.util.spec_from_file_location("validate_production_env", SCRIPT)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def valid_environment() -> dict[str, str]:
    return {
        "REDIS_PASSWORD": "0123456789abcdef" * 4,
        "API_TOKEN": "123456789abcdef0" * 4,
        "APPROVAL_SIGNING_KEY": "23456789abcdef01" * 4,
        "PROXY_CORE_MANAGEMENT_TOKEN": "abcdefghABCDEFGH01234567ijklMNOP",
        "PROXY_CORE_MANAGEMENT_URL": "http://TAILNET_PROXY_IP:8081",
        "TOOL_HTTP_PROXY_URL": "http://proxy-user:proxy-pass@TAILNET_PROXY_IP:8080",
        "ORCHESTRATOR_IMAGE_TAG": "20260716-a1b2c3d4",
        "PLATFORM_EGRESS_SUBNET": "172.31.240.0/24",
        "MIN_PROXY_ACTIVE": "1",
        "MIN_PROXY_CONNECT_CAPABLE": "1",
        "MIN_PROXY_SUCCESS_RATE": "0.0",
    }


def test_validate_accepts_independent_non_placeholder_secrets() -> None:
    MODULE.validate(valid_environment(), proxy_host="TAILNET_PROXY_IP")


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("REDIS_PASSWORD", "replace-with-64-hex-chars"),
        ("API_TOKEN", "a" * 64),
        ("PROXY_CORE_MANAGEMENT_URL", "http://127.0.0.1:8081"),
        ("TOOL_HTTP_PROXY_URL", "http://TAILNET_PROXY_IP:8080"),
        (
            "TOOL_HTTP_PROXY_URL",
            "http://proxy-user:abcdefghABCDEFGH01234567ijklMNOP@TAILNET_PROXY_IP:8080",
        ),
        ("PLATFORM_EGRESS_SUBNET", "8.8.8.0/24"),
    ],
)
def test_validate_rejects_unsafe_values(key: str, value: str) -> None:
    environment = valid_environment()
    environment[key] = value
    with pytest.raises(MODULE.ValidationError):
        MODULE.validate(environment, proxy_host="TAILNET_PROXY_IP")
