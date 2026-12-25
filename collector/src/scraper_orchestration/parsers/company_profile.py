from __future__ import annotations

import os
from typing import Any
from urllib.parse import unquote, urlsplit

from pydantic import Field

from scraper_orchestration.core.contracts import DataSensitivity, ScrapedRecord, ScrapeTask
from scraper_orchestration.core.exceptions import AntibotBlockedError, SessionDisconnectedError
from scraper_orchestration.core.task_scope import task_guard_scope
from scraper_orchestration.storage.artifacts import ArtifactPayload
from scraper_orchestration.worker.base import BaseScraperWorker


class CompanyProfileRecord(ScrapedRecord):
    data: dict[str, Any] = Field(
        description="Browser metadata с сохранением источника; HTML лежит в артефакте."
    )


class CompanyProfileScraper(BaseScraperWorker[CompanyProfileRecord]):
    async def scrape(self, task: ScrapeTask) -> CompanyProfileRecord:
        try:
            from camoufox.async_api import AsyncCamoufox
        except ImportError as exc:
            raise RuntimeError("Install the 'camoufox' extra to run browser workers.") from exc

        browser_proxy = _browser_proxy_from_environment()
        request_headers = _proxy_safe_headers(task.headers) if browser_proxy else task.headers
        transport_transforms = ["response_header_secret_redaction"]
        if browser_proxy:
            transport_transforms.append("drop_sensitive_request_headers_for_proxy_egress")

        async with AsyncCamoufox(headless=True, proxy=browser_proxy) as browser:
            page = await browser.new_page(extra_http_headers=request_headers)
            try:
                response = await page.goto(str(task.target_url), wait_until="domcontentloaded")
                if response is None:
                    raise SessionDisconnectedError("No browser response received.")
                if response.status in {403, 429, 503}:
                    raise AntibotBlockedError(
                        f"Target returned antibot-like status {response.status}."
                    )

                response_status = response.status
                final_url = page.url
                response_headers = await response.all_headers()
                html = await page.content()
            except (TimeoutError, ConnectionError) as exc:
                raise SessionDisconnectedError(str(exc)) from exc
            finally:
                await page.close()

        if self.artifact_store is None:
            raise RuntimeError("company_profile requires a configured success artifact store")
        artifacts = await self.artifact_store.capture_success(
            task=task,
            artifacts=[
                ArtifactPayload(
                    kind="browser_source_html",
                    content=html,
                    content_type="text/html; charset=utf-8",
                    extension="html",
                    sensitivity=DataSensitivity.RESTRICTED,
                )
            ],
        )
        safe_headers = {
            name: ("[REDACTED]" if name.lower() in {"set-cookie", "authorization"} else value)
            for name, value in response_headers.items()
        }
        return CompanyProfileRecord(
            task_id=task.task_id,
            parser_type=task.parser_type,
            tenant_id=task.tenant_id,
            project_id=task.project_id,
            campaign_id=task.campaign_id,
            authorization_scope=task_guard_scope(task),
            correlation_id=task.correlation_id,
            source_url=task.target_url,
            data={
                "requested_url": str(task.target_url),
                "final_url": final_url,
                "response_status": response_status,
                "response_headers": safe_headers,
            },
            source_media_type="text/html",
            source_schema="browser-http-capture/v1",
            tool_image_digest=os.getenv("TOOL_IMAGE_DIGEST"),
            sensitivity=DataSensitivity.RESTRICTED,
            artifacts=artifacts,
            acquisition_parameters={
                "request_header_names": sorted(request_headers),
            },
            metadata={
                "worker": self.__class__.__name__,
                "transport_transforms": transport_transforms,
            },
        )


def _proxy_safe_headers(headers: dict[str, str]) -> dict[str, str]:
    """Remove secrets that must never cross an untrusted proxy egress."""
    blocked_fragments = (
        "authorization",
        "cookie",
        "token",
        "api-key",
        "api_key",
        "secret",
        "password",
    )
    return {
        name: value
        for name, value in headers.items()
        if not any(fragment in name.lower() for fragment in blocked_fragments)
    }

def _browser_proxy_from_environment() -> dict[str, str] | None:
    """Translate the approved worker proxy URL into Playwright/Camoufox's format."""
    raw_proxy = os.getenv("TOOL_HTTP_PROXY_URL", "").strip()
    if not raw_proxy:
        return None
    parsed = urlsplit(raw_proxy)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or not parsed.port:
        raise RuntimeError("TOOL_HTTP_PROXY_URL must be an HTTP proxy URL with host:port")

    proxy: dict[str, str] = {
        "server": f"{parsed.scheme}://{parsed.hostname}:{parsed.port}",
    }
    if parsed.username:
        proxy["username"] = unquote(parsed.username)
    if parsed.password:
        proxy["password"] = unquote(parsed.password)
    return proxy
