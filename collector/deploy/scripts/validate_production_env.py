#!/usr/bin/env python3
"""Fail-closed проверка production env без вывода секретов."""

from __future__ import annotations

import argparse
import ipaddress
import os
import re
import stat
from pathlib import Path
from urllib.parse import unquote, urlsplit


HEX_64 = re.compile(r"^[0-9a-fA-F]{64}$")
IMAGE_TAG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{6,127}$")
PLACEHOLDER_MARKERS = (
    "replace-with",
    "placeholder",
    "change-me",
    "changeme",
    "example-token",
)


class ValidationError(ValueError):
    pass


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line_number, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ValidationError(f"line {line_number}: expected KEY=VALUE")
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", key):
            raise ValidationError(f"line {line_number}: invalid environment key")
        if key in values:
            raise ValidationError(f"line {line_number}: duplicate key {key}")
        values[key] = value
    return values


def validate_file_permissions(path: Path) -> None:
    metadata = path.stat()
    if stat.S_IMODE(metadata.st_mode) & 0o077:
        raise ValidationError("environment file must not be readable or writable by group/other")
    if metadata.st_uid != os.getuid():
        raise ValidationError("environment file must be owned by the deployment user")


def required(values: dict[str, str], key: str) -> str:
    value = values.get(key, "").strip()
    if not value:
        raise ValidationError(f"{key} is required")
    lowered = value.lower()
    if any(marker in lowered for marker in PLACEHOLDER_MARKERS):
        raise ValidationError(f"{key} still contains a placeholder")
    return value


def validate_proxy_url(
    value: str, *, key: str, host: str, port: int, auth: bool
) -> tuple[str, ...]:
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"}:
        raise ValidationError(f"{key} must use http or https")
    if parsed.hostname != host or parsed.port != port:
        raise ValidationError(f"{key} must target the approved Proxy Core endpoint")
    has_auth = parsed.username is not None or parsed.password is not None
    if auth and not has_auth:
        raise ValidationError(f"{key} must contain forward-proxy credentials")
    if not auth and has_auth:
        raise ValidationError(f"{key} must not contain URL userinfo")
    credentials = tuple(
        unquote(part)
        for part in (parsed.username, parsed.password)
        if part is not None and part
    )
    return credentials


def validate(values: dict[str, str], *, proxy_host: str) -> None:
    address = ipaddress.ip_address(proxy_host)
    if address not in ipaddress.ip_network("100.64.0.0/10"):
        raise ValidationError("approved Proxy Core host must be a Tailscale IPv4 address")

    for key in ("REDIS_PASSWORD", "API_TOKEN", "APPROVAL_SIGNING_KEY"):
        secret = required(values, key)
        if not HEX_64.fullmatch(secret):
            raise ValidationError(f"{key} must contain exactly 64 hexadecimal characters")
        if len(set(secret.lower())) < 8:
            raise ValidationError(f"{key} has insufficient character diversity")

    management_token = required(values, "PROXY_CORE_MANAGEMENT_TOKEN")
    if len(management_token) < 32 or len(set(management_token)) < 8:
        raise ValidationError("PROXY_CORE_MANAGEMENT_TOKEN is too short or low-diversity")

    secrets = {
        values["REDIS_PASSWORD"],
        values["API_TOKEN"],
        values["APPROVAL_SIGNING_KEY"],
        management_token,
    }
    if len(secrets) != 4:
        raise ValidationError("Redis, API, approval and management secrets must be independent")

    validate_proxy_url(
        required(values, "PROXY_CORE_MANAGEMENT_URL"),
        key="PROXY_CORE_MANAGEMENT_URL",
        host=proxy_host,
        port=8081,
        auth=False,
    )
    forward_credentials = validate_proxy_url(
        required(values, "TOOL_HTTP_PROXY_URL"),
        key="TOOL_HTTP_PROXY_URL",
        host=proxy_host,
        port=8080,
        auth=True,
    )
    if management_token in forward_credentials:
        raise ValidationError("forward-proxy and management credentials must be independent")

    image_tag = required(values, "ORCHESTRATOR_IMAGE_TAG")
    if not IMAGE_TAG.fullmatch(image_tag):
        raise ValidationError("ORCHESTRATOR_IMAGE_TAG has an invalid release identifier")

    subnet = ipaddress.ip_network(required(values, "PLATFORM_EGRESS_SUBNET"), strict=True)
    if subnet.version != 4 or not subnet.is_private or subnet.prefixlen < 24:
        raise ValidationError("PLATFORM_EGRESS_SUBNET must be a private IPv4 /24 or smaller")

    for key in ("MIN_PROXY_ACTIVE", "MIN_PROXY_CONNECT_CAPABLE"):
        try:
            if int(required(values, key)) < 1:
                raise ValueError
        except ValueError as exc:
            raise ValidationError(f"{key} must be a positive integer") from exc
    try:
        success_rate = float(required(values, "MIN_PROXY_SUCCESS_RATE"))
    except ValueError as exc:
        raise ValidationError("MIN_PROXY_SUCCESS_RATE must be a number") from exc
    if not 0.0 <= success_rate <= 1.0:
        raise ValidationError("MIN_PROXY_SUCCESS_RATE must be between 0 and 1")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("env_file", type=Path)
    parser.add_argument("--proxy-host", default="TAILNET_PROXY_IP")
    args = parser.parse_args()
    try:
        validate_file_permissions(args.env_file)
        validate(read_env(args.env_file), proxy_host=args.proxy_host)
    except (OSError, ValidationError, ValueError) as exc:
        print(f"production env: FAIL: {exc}")
        return 1
    print("production env: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
