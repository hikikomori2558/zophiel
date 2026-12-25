from __future__ import annotations

import ipaddress
import os
import re
from collections.abc import Iterable
from typing import Any
from urllib.parse import urlsplit

from scraper_orchestration.core.contracts import ScrapeTask
from scraper_orchestration.worker.tool_base import ToolOutputError


_DOMAIN_RE = re.compile(
    r"^(?=.{1,253}\.?$)(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)*"
    r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.?$"
)
_PORT_TOKEN_RE = re.compile(r"^(?:[1-9]\d{0,4})(?:-(?:[1-9]\d{0,4}))?$")


def require_string(
    task: ScrapeTask,
    key: str,
    *,
    max_length: int = 1_024,
    allow_whitespace: bool = False,
) -> str:
    value = task.payload.get(key)
    if not isinstance(value, str):
        raise ToolOutputError(f"payload.{key} must be a string")
    value = value.strip()
    if not value:
        raise ToolOutputError(f"payload.{key} must not be empty")
    if len(value) > max_length or "\x00" in value or value.startswith("-"):
        raise ToolOutputError(
            f"payload.{key} is too long, contains NUL, or resembles a CLI option"
        )
    if not allow_whitespace and any(character.isspace() for character in value):
        raise ToolOutputError(f"payload.{key} must not contain whitespace")
    return value


def optional_string(
    task: ScrapeTask,
    key: str,
    *,
    max_length: int = 1_024,
    allow_whitespace: bool = False,
) -> str | None:
    if task.payload.get(key) is None:
        return None
    return require_string(
        task,
        key,
        max_length=max_length,
        allow_whitespace=allow_whitespace,
    )


def string_list(
    task: ScrapeTask,
    key: str,
    *,
    default: Iterable[str] = (),
    maximum_items: int = 100,
    maximum_item_length: int = 256,
    allowed: set[str] | frozenset[str] | None = None,
) -> list[str]:
    value = task.payload.get(key, list(default))
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ToolOutputError(f"payload.{key} must be a list of strings")
    if len(value) > maximum_items:
        raise ToolOutputError(f"payload.{key} contains too many items")
    result: list[str] = []
    for item in value:
        item = item.strip()
        if (
            not item
            or len(item) > maximum_item_length
            or "\x00" in item
            or item.startswith("-")
        ):
            raise ToolOutputError(f"payload.{key} contains an invalid item")
        if allowed is not None and item not in allowed:
            raise ToolOutputError(f"payload.{key} contains unsupported value {item!r}")
        result.append(item)
    return result


def integer(
    task: ScrapeTask,
    key: str,
    *,
    default: int,
    minimum: int,
    maximum: int,
) -> int:
    value = task.payload.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolOutputError(f"payload.{key} must be an integer")
    if value < minimum or value > maximum:
        raise ToolOutputError(f"payload.{key} must be between {minimum} and {maximum}")
    return value


def operator_capped_integer(
    task: ScrapeTask,
    key: str,
    *,
    default: int,
    minimum: int,
    maximum: int,
    cap_environment_variable: str,
) -> int:
    """Проверяю целое из задачи по жёсткому операторскому потолку."""

    configured_cap = os.getenv(cap_environment_variable, "").strip()
    cap = maximum
    if configured_cap:
        try:
            cap = int(configured_cap)
        except ValueError as exc:
            raise ToolOutputError(
                f"{cap_environment_variable} must be an integer"
            ) from exc
        if cap < minimum or cap > maximum:
            raise ToolOutputError(
                f"{cap_environment_variable} must be between {minimum} and {maximum}"
            )

    value = integer(
        task,
        key,
        default=min(default, cap),
        minimum=minimum,
        maximum=maximum,
    )
    if value > cap:
        raise ToolOutputError(
            f"payload.{key} exceeds operator cap {cap_environment_variable}={cap}"
        )
    return value


def boolean(task: ScrapeTask, key: str, *, default: bool = False) -> bool:
    value = task.payload.get(key, default)
    if not isinstance(value, bool):
        raise ToolOutputError(f"payload.{key} must be a boolean")
    return value


def proxy_url(
    task: ScrapeTask,
    *,
    schemes: frozenset[str] = frozenset({"http", "https", "socks4", "socks5", "socks5h"}),
) -> str | None:
    value = optional_string(task, "proxy_url", max_length=2_048)
    if value is None:
        return None
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise ToolOutputError(f"payload.proxy_url is invalid: {exc}") from exc
    if parsed.scheme.lower() not in schemes or not parsed.hostname or port is None:
        raise ToolOutputError(
            f"payload.proxy_url must use one of {sorted(schemes)} and include host:port"
        )
    return value


def domain(task: ScrapeTask, key: str = "domain") -> str:
    value = require_string(task, key, max_length=253).lower().rstrip(".")
    if not _DOMAIN_RE.fullmatch(value):
        raise ToolOutputError(f"payload.{key} must be a valid DNS domain")
    return value


def username(task: ScrapeTask, key: str = "username") -> str:
    value = require_string(task, key, max_length=128)
    if value in {".", ".."} or any(character in value for character in ("/", "\\")):
        raise ToolOutputError(f"payload.{key} contains unsafe path characters")
    return value


def ip_or_domain(value: Any, *, field_name: str) -> str:
    if not isinstance(value, str):
        raise ToolOutputError(f"{field_name} must be a string")
    value = value.strip().rstrip(".")
    if not value or len(value) > 253 or "\x00" in value:
        raise ToolOutputError(f"{field_name} is invalid")
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        if not _DOMAIN_RE.fullmatch(value):
            raise ToolOutputError(f"{field_name} must be an IP address or DNS domain")
    return value.lower()


def ipv4_network(task: ScrapeTask, key: str = "cidr") -> str:
    value = require_string(task, key, max_length=64)
    try:
        network = ipaddress.ip_network(value, strict=False)
    except ValueError as exc:
        raise ToolOutputError(f"payload.{key} must be a valid CIDR") from exc
    if network.version != 4:
        raise ToolOutputError(f"payload.{key} must be an IPv4 CIDR")
    return str(network)


def ports(task: ScrapeTask, key: str = "ports", *, maximum_tokens: int = 128) -> list[str]:
    values = task.payload.get(key)
    if not isinstance(values, list) or not values or len(values) > maximum_tokens:
        raise ToolOutputError(f"payload.{key} must be a non-empty list")
    normalized: list[str] = []
    for value in values:
        token = str(value).strip()
        if not _PORT_TOKEN_RE.fullmatch(token):
            raise ToolOutputError(f"payload.{key} contains invalid port/range {token!r}")
        bounds = [int(part) for part in token.split("-", 1)]
        if any(bound > 65_535 for bound in bounds) or (
            len(bounds) == 2 and bounds[0] > bounds[1]
        ):
            raise ToolOutputError(f"payload.{key} contains invalid port/range {token!r}")
        normalized.append(token)
    return normalized


def ensure_choice(task: ScrapeTask, key: str, choices: frozenset[str], *, default: str) -> str:
    value = task.payload.get(key, default)
    if not isinstance(value, str) or value not in choices:
        raise ToolOutputError(f"payload.{key} must be one of {sorted(choices)}")
    return value
