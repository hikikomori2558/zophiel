from __future__ import annotations

import aiohttp
import structlog


class Notifier:
    async def send(self, message: str, **fields: object) -> None:
        raise NotImplementedError


class LogNotifier(Notifier):
    def __init__(self) -> None:
        self.log = structlog.get_logger(self.__class__.__name__)

    async def send(self, message: str, **fields: object) -> None:
        self.log.warning("notification", message=message, **fields)


class WebhookNotifier(Notifier):
    def __init__(self, webhook_url: str) -> None:
        self.webhook_url = webhook_url
        self.log = structlog.get_logger(self.__class__.__name__)

    async def send(self, message: str, **fields: object) -> None:
        payload = {"message": message, **fields}
        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(self.webhook_url, json=payload) as response:
                    response.raise_for_status()
        except Exception as exc:
            self.log.error("notification_failed", error=str(exc), payload=payload)
