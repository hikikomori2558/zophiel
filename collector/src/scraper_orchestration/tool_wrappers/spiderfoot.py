from __future__ import annotations

import os
from urllib.parse import unquote, urlsplit


def _install_proxy_override(proxy_url: str) -> None:
    parsed = urlsplit(proxy_url)
    scheme_to_type = {
        "http": "HTTP",
        "https": "HTTP",
        "socks4": "4",
        "socks5": "5",
        "socks5h": "TOR",
    }
    proxy_type = scheme_to_type.get(parsed.scheme.lower())
    if proxy_type is None or parsed.hostname is None or parsed.port is None:
        raise ValueError("TOOL_TASK_PROXY_URL must contain a supported scheme and host:port")

    from spiderfoot.db import SpiderFootDb

    original_config_get = SpiderFootDb.configGet

    def config_get_with_proxy(self) -> dict:
        config = original_config_get(self)
        config.update(
            {
                "_socks1type": proxy_type,
                "_socks2addr": parsed.hostname,
                "_socks3port": str(parsed.port),
                "_socks4user": unquote(parsed.username or ""),
                "_socks5pwd": unquote(parsed.password or ""),
            }
        )
        return config

    SpiderFootDb.configGet = config_get_with_proxy


def main() -> None:
    proxy_url = os.getenv("TOOL_TASK_PROXY_URL", "").strip()
    if proxy_url:
        _install_proxy_override(proxy_url)
    import sf

    sf.main()


if __name__ == "__main__":
    main()
