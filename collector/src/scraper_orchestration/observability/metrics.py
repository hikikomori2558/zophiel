from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

TASKS_CONSUMED = Counter(
    "scraper_tasks_consumed_total",
    "Задачи, полученные из Redis Streams.",
    ["parser_type"],
)
TASKS_SUCCEEDED = Counter(
    "scraper_tasks_succeeded_total",
    "Задачи, выполненные успешно.",
    ["parser_type"],
)
TASKS_FAILED = Counter(
    "scraper_tasks_failed_total",
    "Задачи, завершившиеся ошибкой до окончательного перенаправления в retry или DLQ.",
    ["parser_type", "error_type"],
)
TASKS_RETRIED = Counter(
    "scraper_tasks_retried_total",
    "Задачи, запланированные для повторного выполнения.",
    ["parser_type"],
)
TASKS_DLQ = Counter(
    "scraper_tasks_dlq_total",
    "Задачи, перемещённые в поток недоставленных сообщений.",
    ["parser_type", "error_type"],
)
TASKS_DEDUPED = Counter(
    "scraper_tasks_deduped_total",
    "Задачи, отклонённые по ключу дедупликации.",
    ["parser_type"],
)
TASKS_RECLAIMED = Counter(
    "scraper_tasks_reclaimed_total",
    "Ожидающие задачи Redis Streams, возвращённые воркерами в обработку.",
    ["parser_type"],
)
TASK_LEASE_REFRESHED = Counter(
    "scraper_task_lease_refreshed_total",
    "Аренды ожидающих задач, продлённые активными воркерами.",
    ["parser_type"],
)
TASK_LEASE_REFRESH_FAILED = Counter(
    "scraper_task_lease_refresh_failed_total",
    "Ошибки продления аренды ожидающих задач.",
    ["parser_type"],
)
TASK_DURATION = Histogram(
    "scraper_task_duration_seconds",
    "Продолжительность выполнения задачи.",
    ["parser_type"],
)
WORKER_STATUS = Gauge(
    "scraper_worker_status",
    "Текущее состояние воркера в gauge с labels.",
    ["worker_id", "parser_type", "status"],
)
REDIS_STREAM_LENGTH = Gauge(
    "scraper_redis_stream_length",
    "Длина потока Redis, наблюдаемая через control API.",
    ["stream"],
)
PROXY_CORE_READY = Gauge(
    "scraper_proxy_core_ready",
    "Готовность Agentic Proxy Core: 1 означает готовность.",
)
PROXY_CORE_CONNECT_CAPABLE = Gauge(
    "scraper_proxy_core_connect_capable",
    "Количество прокси Agentic Proxy Core с поддержкой CONNECT.",
)
