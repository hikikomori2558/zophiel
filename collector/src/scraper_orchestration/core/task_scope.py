from __future__ import annotations

import hashlib
import ipaddress
import re
from collections.abc import Mapping
from urllib.parse import urlsplit

from scraper_orchestration.core.contracts import ScrapeTask
from scraper_orchestration.core.tool_policy import parser_requires_target_authorization


_TARGET_SEPARATOR = re.compile(r"[,;\n]")
_URL_TARGET_PARSERS = frozenset(
    {
        "regional_source",
        "company_profile",
        "nuclei_scan",
        "favfreak_favicon_scan",
        "photon_crawl",
        "gowitness_capture",
        "trufflehog_repository_scan",
        # Задачи по PII и перебору аккаунтов используют target_url как явную область
        # авторизации арендатора; сам идентификатор не является списком разрешённых DNS.
        "holehe_email_lookup",
        "ignorant_phone_lookup",
        "toutatis_instagram_lookup",
    }
)
_PAYLOAD_TARGET_PARSERS = frozenset(
    {"spiderfoot_scan", "bbot_scan", "nettacker_scan"}
)
_PAYLOAD_DOMAIN_PARSERS = frozenset({"amass_enum"})
_PAYLOAD_CIDR_PARSERS = frozenset({"masscan_scan", "zmap_scan"})
_SERVICE_TARGET_PARSERS = frozenset({"zgrab2_grab"})
_NO_GUARD_SCOPE_PARSERS = frozenset(
    {"sherlock_lookup", "maigret_lookup", "ivre_query"}
)


class TaskScopeError(ValueError):
    """Задача не определяет ровно одну проверенную цель исполнения."""


def task_guard_target(task: ScrapeTask) -> str | None:
    """Возвращаю фактическую цель парсера, а не устаревшую URL-метку.

    Каждая задача инструмента намеренно несёт одну цель исполнения. Так учёт
    retry, rate limit, backlog и circuit breaker остаётся атомарным, а caller не
    может спрятать несколько целей за одним техническим ``target_url``.
    """

    parser_type = task.parser_type
    if parser_type in _NO_GUARD_SCOPE_PARSERS:
        return None
    if parser_type in _URL_TARGET_PARSERS:
        return str(task.target_url)
    if parser_type in _PAYLOAD_TARGET_PARSERS:
        return _single_target(task.payload.get("target"), "payload.target")
    if parser_type in _PAYLOAD_DOMAIN_PARSERS:
        return _single_target(task.payload.get("domain"), "payload.domain")
    if parser_type in _PAYLOAD_CIDR_PARSERS:
        return _single_target(task.payload.get("cidr"), "payload.cidr")
    if parser_type in _SERVICE_TARGET_PARSERS:
        service = task.payload.get("service")
        if not isinstance(service, Mapping):
            raise TaskScopeError("payload.service must be a discovered service object")
        return _single_target(service.get("host"), "payload.service.host")
    if parser_requires_target_authorization(parser_type):
        raise TaskScopeError(f"parser {parser_type!r} has no reviewed target mapping")
    return None


def task_authorization_targets(task: ScrapeTask) -> tuple[str, ...]:
    if not parser_requires_target_authorization(task.parser_type):
        return ()
    target = task_guard_target(task)
    if target is None:
        raise TaskScopeError("active scan target is missing")
    return (target,)


def task_guard_scope(task: ScrapeTask) -> str | None:
    target = task_guard_target(task)
    if target is None:
        return None
    return target_scope_token(target)


def target_scope_token(target: str) -> str:
    identity = _canonical_target_identity(target)
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    return f"v1-{digest}"


def _single_target(value: object, field_name: str) -> str:
    if not isinstance(value, str):
        raise TaskScopeError(f"{field_name} must be a string")
    target = value.strip()
    if not target:
        raise TaskScopeError(f"{field_name} must not be empty")
    if _TARGET_SEPARATOR.search(target):
        raise TaskScopeError(
            f"{field_name} must identify one target; submit separate tasks for multiple targets"
        )
    return target


def _canonical_target_identity(raw_target: str) -> str:
    value = raw_target.strip()
    if not value:
        raise TaskScopeError("target must not be empty")

    if "/" in value and "://" not in value:
        try:
            network = ipaddress.ip_network(value.strip("[]"), strict=False)
        except ValueError:
            pass
        else:
            if network.num_addresses == 1:
                return f"ip:{network.network_address.compressed}"
            return f"net:{network.with_prefixlen}"

    try:
        address = ipaddress.ip_address(value.strip("[]"))
    except ValueError:
        pass
    else:
        return f"ip:{address.compressed}"

    try:
        parsed = urlsplit(value if "://" in value else f"//{value}")
        host = parsed.hostname
        _ = parsed.port
    except ValueError as exc:
        raise TaskScopeError("target URL or host:port is invalid") from exc
    if not host:
        raise TaskScopeError("target hostname is missing")

    try:
        address = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        pass
    else:
        return f"ip:{address.compressed}"

    normalized = host.lower().rstrip(".")
    try:
        ascii_domain = normalized.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise TaskScopeError("target domain is invalid") from exc
    labels = ascii_domain.split(".")
    if (
        not ascii_domain
        or len(ascii_domain) > 253
        or any(
            not label
            or len(label) > 63
            or label.startswith("-")
            or label.endswith("-")
            or not re.fullmatch(r"[a-z0-9-]+", label)
            for label in labels
        )
    ):
        raise TaskScopeError("target domain is invalid")
    return f"dns:{ascii_domain}"
