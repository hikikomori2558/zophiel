from __future__ import annotations

from aiohttp import web


class WorkerHealthState:
    def __init__(self) -> None:
        self.healthy = True
        self.reason: str | None = None
        self.consecutive_poisons = 0

    def mark_healthy(self) -> None:
        self.healthy = True
        self.reason = None
        self.consecutive_poisons = 0

    def record_poison(self, *, threshold: int, reason: str) -> None:
        self.consecutive_poisons += 1
        self.reason = reason
        if self.consecutive_poisons >= threshold:
            self.healthy = False


class WorkerHealthServer:
    def __init__(
        self,
        *,
        state: WorkerHealthState,
        host: str = "0.0.0.0",
        port: int = 8081,
    ) -> None:
        self.state = state
        self.host = host
        self.port = port
        self._runner: web.AppRunner | None = None

    async def start(self) -> None:
        app = web.Application()
        app.router.add_get("/health", self._health)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, self.host, self.port)
        await site.start()

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    async def _health(self, _: web.Request) -> web.Response:
        status = 200 if self.state.healthy else 503
        return web.json_response(
            {
                "ok": self.state.healthy,
                "reason": self.state.reason,
                "consecutive_poisons": self.state.consecutive_poisons,
            },
            status=status,
        )
