from __future__ import annotations

import argparse
import base64
import hashlib
import json
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx
import mmh3


MAX_FAVICON_BYTES = 1_000_000
MAX_REDIRECTS = 3
_REDIRECT_STATUS_CODES = frozenset({301, 302, 303, 307, 308})


def _validated_http_url(url: str, *, expected_hostname: str | None = None) -> str:
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or parsed.hostname is None:
        raise ValueError("favicon URL must use http or https and include a host")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("favicon URL must not contain credentials")
    if expected_hostname is not None and parsed.hostname.lower() != expected_hostname:
        raise ValueError("favicon redirect changed the authorized target host")
    return url


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--timeout", type=float, default=10.0)
    args = parser.parse_args()
    if args.timeout < 1 or args.timeout > 60:
        parser.error("--timeout must be between 1 and 60 seconds")

    requested_url = _validated_http_url(args.url)
    favicon_url = _validated_http_url(
        urljoin(requested_url.rstrip("/") + "/", "favicon.ico")
    )
    expected_hostname = urlsplit(favicon_url).hostname
    if expected_hostname is None:  # Защитная проверка; _validated_http_url уже это обеспечивает.
        raise ValueError("favicon URL does not contain a host")
    expected_hostname = expected_hostname.lower()
    body = bytearray()
    redirect_chain: list[str] = []
    with httpx.Client(
        timeout=args.timeout,
        follow_redirects=False,
        verify=True,
        trust_env=True,
    ) as client:
        current_url = favicon_url
        for redirect_count in range(MAX_REDIRECTS + 1):
            with client.stream("GET", current_url) as response:
                if response.status_code in _REDIRECT_STATUS_CODES:
                    if redirect_count >= MAX_REDIRECTS:
                        raise ValueError(f"favicon response exceeds {MAX_REDIRECTS} redirects")
                    location = response.headers.get("location")
                    if not location:
                        raise ValueError("favicon redirect is missing a Location header")
                    current_url = _validated_http_url(
                        urljoin(str(response.url), location),
                        expected_hostname=expected_hostname,
                    )
                    redirect_chain.append(current_url)
                    continue

                response.raise_for_status()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_FAVICON_BYTES:
                        raise ValueError("favicon response exceeds 1000000 bytes")
                final_url = str(response.url)
                status_code = response.status_code
                content_type = response.headers.get("content-type")
                break
        else:  # pragma: no cover - цикл либо завершается успешно, либо падает на лимите.
            raise RuntimeError("unreachable redirect loop state")

    raw = bytes(body)
    output = Path(args.output)
    if output.is_symlink():
        raise ValueError("favicon output must not be a symlink")
    output.write_bytes(raw)
    print(
        json.dumps(
            {
                "requested_url": requested_url,
                "favicon_url": favicon_url,
                "final_url": final_url,
                "redirect_chain": redirect_chain,
                "status_code": status_code,
                "content_type": content_type,
                "size_bytes": len(raw),
                "body_sha256": hashlib.sha256(raw).hexdigest(),
                "mmh3_favicon_hash": mmh3.hash(base64.encodebytes(raw)),
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
