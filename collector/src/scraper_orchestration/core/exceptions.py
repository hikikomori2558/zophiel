from __future__ import annotations

class ScraperError(Exception):
    """Базовая ошибка worker-а парсера."""

    retryable = False


class ProxyNetworkError(ScraperError):
    """Proxy или сетевой транспорт отказал до обработки страницы."""

    retryable = True


class BrowserCrashError(ScraperError):
    """Browser engine упал, завис или стал небезопасным для текущего pod."""

    retryable = True
    poisons_worker = True


class SessionDisconnectedError(ProxyNetworkError):
    """Совместимый alias для прерванных proxy/browser sessions."""


class AntibotBlockedError(ScraperError):
    """Антибот-защита цели заблокировала worker."""

    retryable = True
    proxy_feedback_action = "downrank_ip"


class AccessChallengeRequiredError(AntibotBlockedError):
    """CAPTCHA/access challenge требует разрешённого оператором resume.

    Я намеренно запрещаю слепые повторы: они сжигают лимиты источника и могут
    превратить интерактивный барьер в блокировку. Вместо этого runtime
    паркует задачу в отдельном stream интерактивных барьеров.
    """

    retryable = False

    def __init__(
        self,
        message: str,
        *,
        source_id: str | None = None,
        challenge_type: str = "access_challenge",
    ) -> None:
        super().__init__(message)
        self.source_id = source_id
        self.challenge_type = challenge_type


class OutputPublishError(ScraperError):
    """Проверенный output не удалось опубликовать."""

    retryable = True


class ValidationScraperError(ScraperError):
    """Output парсера не прошёл заявленный контракт данных."""

    retryable = False


class ProxyCoreUnavailableError(ScraperError):
    """Proxy Core недоступен или не достиг порогов готовности."""

    retryable = True


class DomainCircuitOpenError(ScraperError):
    """Runtime circuit breaker временно приостановил домен."""

    retryable = True


class TaskExecutionTimeoutError(ScraperError):
    """Worker превысил жёсткий timeout одной задачи."""

    retryable = True
    poisons_worker = True


class DeadlineExceededError(ScraperError):
    """Deadline задачи истёк до начала исполнения."""

    retryable = False


class ApprovalLeaseInvalidError(ScraperError):
    """Я не пускаю задачу дальше, если approval просрочен, отозван или не совпал."""

    retryable = False


class ParsingDataError(ScraperError):
    """Страница загрузилась, но parser не извлёк ожидаемые прикладные данные."""

    retryable = False


class TargetAuthorizationError(ScraperError):
    """Активная задача инструмента нацелена за пределы разрешённого scope."""

    retryable = False
