from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass


RestartCallback = Callable[[str], Awaitable[None]]


class RestartBackend:
    async def restart(self, parser_type: str) -> None:
        raise NotImplementedError


@dataclass
class CallbackRestartBackend(RestartBackend):
    callback: RestartCallback

    async def restart(self, parser_type: str) -> None:
        await self.callback(parser_type)


@dataclass
class DockerRestartBackend(RestartBackend):
    container_by_parser_type: dict[str, str]

    async def restart(self, parser_type: str) -> None:
        import asyncio

        def _restart() -> None:
            import docker

            client = docker.from_env()
            container_name = self.container_by_parser_type[parser_type]
            client.containers.get(container_name).restart()

        await asyncio.to_thread(_restart)
