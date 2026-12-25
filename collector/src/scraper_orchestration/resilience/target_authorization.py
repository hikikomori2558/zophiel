from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import urlsplit

from scraper_orchestration.core.contracts import ScrapeTask
from scraper_orchestration.core.task_scope import (
    TaskScopeError,
    task_authorization_targets,
)
from scraper_orchestration.core.tool_policy import parser_requires_target_authorization


_LIST_SEPARATOR = re.compile(r"[,;\n]")
@dataclass(frozen=True)
class TargetAuthorizationDecision:
    allowed: bool
    reason: str | None = None


def split_allowlist(value: str | Iterable[str] | None) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        values = _LIST_SEPARATOR.split(value)
    else:
        values = value
    return tuple(item.strip() for item in values if item and item.strip())


class TargetAuthorizer:
    """Default-deny авторизация парсеров, способных к активному сканированию.

    Запись домена разрешает точный домен и его subdomains. Запись сети разрешает
    IP и target CIDR только тогда, когда разрешённая сеть полностью содержит
    запрошенную; одного пересечения НЕДОСТАТОЧНО. Каждая распознанная цель задачи
    ОБЯЗАНА пройти авторизацию.
    """

    def __init__(
        self,
        *,
        allowed_domains: str | Iterable[str] | None = None,
        allowed_cidrs: str | Iterable[str] | None = None,
    ) -> None:
        self.allowed_domains = frozenset(
            self._normalize_allowed_domain(item) for item in split_allowlist(allowed_domains)
        )
        try:
            self.allowed_networks = tuple(
                ipaddress.ip_network(item, strict=False)
                for item in split_allowlist(allowed_cidrs)
            )
        except ValueError as exc:
            raise ValueError(f"Invalid active-scan CIDR allow-list entry: {exc}") from exc

    def authorize(self, task: ScrapeTask) -> TargetAuthorizationDecision:
        if not parser_requires_target_authorization(task.parser_type):
            return TargetAuthorizationDecision(True)

        try:
            targets = task_authorization_targets(task)
        except TaskScopeError:
            return TargetAuthorizationDecision(False, "active_scan_target_invalid")
        if not targets:
            return TargetAuthorizationDecision(False, "active_scan_target_missing")

        for target in targets:
            classified = self._classify_target(target)
            if classified is None:
                return TargetAuthorizationDecision(False, "active_scan_target_invalid")
            kind, value = classified
            if kind == "domain":
                if not self._domain_allowed(str(value)):
                    return TargetAuthorizationDecision(
                        False,
                        "active_scan_target_not_authorized",
                    )
            elif not self._network_allowed(value):
                return TargetAuthorizationDecision(
                    False,
                    "active_scan_target_not_authorized",
                )

        return TargetAuthorizationDecision(True)

    def _classify_target(
        self,
        raw_value: str,
    ) -> tuple[str, str | ipaddress.IPv4Network | ipaddress.IPv6Network] | None:
        value = raw_value.strip()
        if not value:
            return None

        if "://" not in value:
            try:
                network = ipaddress.ip_network(value.strip("[]"), strict=False)
                return "network", network
            except ValueError:
                pass

        if "://" in value:
            try:
                value = urlsplit(value).hostname or ""
            except ValueError:
                return None
        elif "/" not in value:
            # Принимаю host:port и IPv6:port в квадратных скобках, но не считаю
            # порт частью субъекта авторизации.
            try:
                parsed = urlsplit(f"//{value}")
                if parsed.hostname:
                    value = parsed.hostname
            except ValueError:
                return None

        value = value.strip().strip("[]").rstrip(".")
        if not value:
            return None

        try:
            network = ipaddress.ip_network(value, strict=False)
            return "network", network
        except ValueError:
            pass

        try:
            normalized = self._normalize_domain(value)
        except ValueError:
            return None
        return "domain", normalized

    def _domain_allowed(self, domain: str) -> bool:
        return any(
            domain == allowed or domain.endswith(f".{allowed}")
            for allowed in self.allowed_domains
        )

    def _network_allowed(
        self,
        target: ipaddress.IPv4Network | ipaddress.IPv6Network,
    ) -> bool:
        return any(
            target.version == allowed.version and target.subnet_of(allowed)
            for allowed in self.allowed_networks
        )

    @classmethod
    def _normalize_allowed_domain(cls, value: str) -> str:
        normalized = value.strip()
        if normalized.startswith("*."):
            normalized = normalized[2:]
        if "://" in normalized:
            normalized = urlsplit(normalized).hostname or ""
        return cls._normalize_domain(normalized)

    @staticmethod
    def _normalize_domain(value: str) -> str:
        normalized = value.strip().lower().rstrip(".")
        if not normalized or len(normalized) > 253:
            raise ValueError("invalid domain")
        try:
            ascii_domain = normalized.encode("idna").decode("ascii")
        except UnicodeError as exc:
            raise ValueError("invalid IDNA domain") from exc
        labels = ascii_domain.split(".")
        if any(
            not label
            or len(label) > 63
            or label.startswith("-")
            or label.endswith("-")
            or not re.fullmatch(r"[a-z0-9-]+", label)
            for label in labels
        ):
            raise ValueError("invalid domain")
        return ascii_domain
