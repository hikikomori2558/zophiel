from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from scraper_orchestration.core.contracts import ScrapeTask


class ToolProxyKind(str, Enum):
    NONE = "none"
    HTTP = "http"
    SOCKS = "socks"


class ToolExecutionClass(str, Enum):
    MICRO = "micro"
    HEAVY = "heavy"
    META = "meta"
    RAW_PRIVILEGED = "raw_privileged"


@dataclass(frozen=True)
class ToolPolicy:
    active_scan: bool
    default_proxy: ToolProxyKind = ToolProxyKind.NONE
    proxy_required: bool = False
    execution_class: ToolExecutionClass = ToolExecutionClass.MICRO
    cacheable: bool = True


# Я намеренно держу правила консервативными. Зарегистрированный парсер, которого
# нет в таблице, считается активным сканером и не получает неявный прокси. Поэтому
# новые интеграции остаются запрещёнными по умолчанию до проверки их сетевого поведения.
TOOL_POLICIES: dict[str, ToolPolicy] = {
    # Пассивный сбор всё равно ограничен неизменяемыми проверенными профилями
    # источников через RegionalSourceWorker. HTTP-прокси необязателен; задача
    # вправе выбрать только одобренный оператором endpoint.
    "regional_source": ToolPolicy(
        active_scan=False,
        default_proxy=ToolProxyKind.HTTP,
        proxy_required=False,
        execution_class=ToolExecutionClass.MICRO,
    ),
    "company_profile": ToolPolicy(
        active_scan=False,
        execution_class=ToolExecutionClass.HEAVY,
    ),
    "sherlock_lookup": ToolPolicy(
        active_scan=False,
        default_proxy=ToolProxyKind.HTTP,
        proxy_required=True,
    ),
    "maigret_lookup": ToolPolicy(
        active_scan=False,
        default_proxy=ToolProxyKind.HTTP,
        proxy_required=True,
    ),
    "spiderfoot_scan": ToolPolicy(
        active_scan=True,
        default_proxy=ToolProxyKind.HTTP,
        proxy_required=True,
        execution_class=ToolExecutionClass.HEAVY,
    ),
    "nuclei_scan": ToolPolicy(
        active_scan=True,
        default_proxy=ToolProxyKind.HTTP,
        proxy_required=True,
    ),
    "amass_enum": ToolPolicy(
        active_scan=True,
        default_proxy=ToolProxyKind.HTTP,
        proxy_required=True,
        execution_class=ToolExecutionClass.HEAVY,
    ),
    "bbot_scan": ToolPolicy(
        active_scan=True,
        default_proxy=ToolProxyKind.HTTP,
        proxy_required=True,
        execution_class=ToolExecutionClass.HEAVY,
    ),
    "nettacker_scan": ToolPolicy(
        active_scan=True,
        default_proxy=ToolProxyKind.SOCKS,
        execution_class=ToolExecutionClass.HEAVY,
    ),
    # У текущего ZGrab2 нет контракта исходящего HTTP/SOCKS-прокси; оставляю прямой доступ.
    "zgrab2_grab": ToolPolicy(active_scan=True),
    "masscan_scan": ToolPolicy(
        active_scan=True,
        execution_class=ToolExecutionClass.RAW_PRIVILEGED,
    ),
    "zmap_scan": ToolPolicy(
        active_scan=True,
        execution_class=ToolExecutionClass.RAW_PRIVILEGED,
    ),
    # Адаптер исполняет через scancli/view только запросы к базе данных на чтение.
    "ivre_query": ToolPolicy(active_scan=False),
    "holehe_email_lookup": ToolPolicy(
        active_scan=True,
        default_proxy=ToolProxyKind.HTTP,
        proxy_required=True,
        cacheable=False,
    ),
    "ignorant_phone_lookup": ToolPolicy(
        active_scan=True,
        default_proxy=ToolProxyKind.HTTP,
        proxy_required=True,
        cacheable=False,
    ),
    "toutatis_instagram_lookup": ToolPolicy(
        active_scan=True,
        default_proxy=ToolProxyKind.HTTP,
        proxy_required=True,
        cacheable=False,
    ),
    "favfreak_favicon_scan": ToolPolicy(
        active_scan=True,
        default_proxy=ToolProxyKind.HTTP,
        proxy_required=True,
    ),
    "photon_crawl": ToolPolicy(
        active_scan=True,
        default_proxy=ToolProxyKind.HTTP,
        proxy_required=True,
        execution_class=ToolExecutionClass.HEAVY,
    ),
    "gowitness_capture": ToolPolicy(
        active_scan=True,
        default_proxy=ToolProxyKind.HTTP,
        proxy_required=True,
        execution_class=ToolExecutionClass.HEAVY,
    ),
    "trufflehog_repository_scan": ToolPolicy(
        active_scan=True,
        default_proxy=ToolProxyKind.HTTP,
        proxy_required=True,
        execution_class=ToolExecutionClass.HEAVY,
        cacheable=False,
    ),
}

DEFAULT_ACTIVE_SCAN_PARSER_TYPES = frozenset(
    parser_type for parser_type, policy in TOOL_POLICIES.items() if policy.active_scan
)


def policy_for_parser(parser_type: str) -> ToolPolicy:
    return TOOL_POLICIES.get(parser_type, ToolPolicy(active_scan=True))


def parser_requires_target_authorization(parser_type: str) -> bool:
    return policy_for_parser(parser_type).active_scan


def approved_proxy_urls(
    *,
    http_proxy_url: str | None,
    socks_proxy_url: str | None,
    additional_proxy_urls: str | None = None,
) -> frozenset[str]:
    approved = {
        value.strip()
        for value in (http_proxy_url, socks_proxy_url)
        if isinstance(value, str) and value.strip()
    }
    if additional_proxy_urls:
        approved.update(
            value.strip()
            for value in additional_proxy_urls.replace("\n", ";").split(";")
            if value.strip()
        )
    return frozenset(approved)


def task_proxy_validation_error(
    task: ScrapeTask,
    *,
    http_proxy_url: str | None,
    socks_proxy_url: str | None,
    additional_proxy_urls: str | None = None,
) -> str | None:
    policy = policy_for_parser(task.parser_type)
    configured = task.payload.get("proxy_url")
    if configured is None or (isinstance(configured, str) and not configured.strip()):
        return "required_proxy_not_configured" if policy.proxy_required else None
    if not isinstance(configured, str):
        return "proxy_url_invalid"
    if policy.default_proxy == ToolProxyKind.NONE:
        return "proxy_not_supported_for_parser"
    if configured.strip() not in approved_proxy_urls(
        http_proxy_url=http_proxy_url,
        socks_proxy_url=socks_proxy_url,
        additional_proxy_urls=additional_proxy_urls,
    ):
        return "proxy_endpoint_not_approved"
    return None


def enrich_task_with_default_proxy(
    task: ScrapeTask,
    *,
    http_proxy_url: str | None,
    socks_proxy_url: str | None,
) -> ScrapeTask:
    """Добавляю проверенный proxy default, не перезаписывая routing задачи.

    Одной настройки proxy недостаточно: raw/direct tools намеренно не получают
    ``proxy_url``, чтобы задача не могла выдумать несуществующий маршрут.
    """

    configured_proxy = task.payload.get("proxy_url")
    if isinstance(configured_proxy, str) and configured_proxy.strip():
        return task

    kind = policy_for_parser(task.parser_type).default_proxy
    proxy_url = None
    if kind == ToolProxyKind.HTTP:
        proxy_url = http_proxy_url
    elif kind == ToolProxyKind.SOCKS:
        proxy_url = socks_proxy_url

    if not proxy_url:
        return task

    payload = dict(task.payload)
    payload["proxy_url"] = proxy_url
    return task.model_copy(update={"payload": payload})
