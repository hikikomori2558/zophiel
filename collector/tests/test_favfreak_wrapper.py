from __future__ import annotations

import importlib
import sys
from types import ModuleType
from unittest.mock import patch

import pytest


def _wrapper_module():
    fake_mmh3 = ModuleType("mmh3")
    fake_mmh3.hash = lambda _value: 0  # type: ignore[attr-defined]
    with patch.dict(sys.modules, {"mmh3": fake_mmh3}):
        return importlib.import_module(
            "scraper_orchestration.tool_wrappers.favfreak_json"
        )


def test_favicon_url_rejects_cross_host_redirect() -> None:
    wrapper = _wrapper_module()

    assert wrapper._validated_http_url(
        "https://example.com/favicon.ico",
        expected_hostname="example.com",
    ) == "https://example.com/favicon.ico"
    with pytest.raises(ValueError, match="authorized target host"):
        wrapper._validated_http_url(
            "https://metadata.internal/favicon.ico",
            expected_hostname="example.com",
        )


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "https://user:password@example.com/favicon.ico",
        "https:///favicon.ico",
    ],
)
def test_favicon_url_requires_safe_http_target(url: str) -> None:
    wrapper = _wrapper_module()

    with pytest.raises(ValueError):
        wrapper._validated_http_url(url)
