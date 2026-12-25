from scraper_orchestration.parsers.company_profile import (
    _browser_proxy_from_environment,
    _proxy_safe_headers,
)


def test_browser_proxy_is_absent_without_worker_proxy(monkeypatch) -> None:
    monkeypatch.delenv("TOOL_HTTP_PROXY_URL", raising=False)
    assert _browser_proxy_from_environment() is None


def test_browser_proxy_uses_credentialed_proxy_core_url(monkeypatch) -> None:
    monkeypatch.setenv("TOOL_HTTP_PROXY_URL", "http://proxy:token%2Fvalue@TAILNET_PROXY_IP:8080")

    assert _browser_proxy_from_environment() == {
        "server": "http://TAILNET_PROXY_IP:8080",
        "username": "proxy",
        "password": "token/value",
    }


def test_browser_proxy_drops_sensitive_task_headers() -> None:
    assert _proxy_safe_headers(
        {
            "Accept-Language": "ru-RU",
            "Authorization": "Bearer secret",
            "Cookie": "session=secret",
            "X-Api-Key": "secret",
        }
    ) == {"Accept-Language": "ru-RU"}
