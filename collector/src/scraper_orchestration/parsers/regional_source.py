from __future__ import annotations

import csv
import hashlib
import io
import json
import os
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urljoin, urlsplit

import aiohttp
from pydantic import Field

from scraper_orchestration.core.contracts import DataSensitivity, ScrapedRecord, ScrapeTask
from scraper_orchestration.core.exceptions import (
    AccessChallengeRequiredError,
    ParsingDataError,
    SessionDisconnectedError,
)
from scraper_orchestration.core.task_scope import task_guard_scope
from scraper_orchestration.core.tool_policy import approved_proxy_urls
from scraper_orchestration.regional.catalog import (
    RegionalSourceCatalog,
    RegionalSourceProfile,
    SourceAccess,
    SourceTransport,
)
from scraper_orchestration.storage.artifacts import ArtifactPayload
from scraper_orchestration.worker.base import BaseScraperWorker

UTC = timezone.utc
_SAFE_TASK_PAYLOAD_KEYS = frozenset({"source_id", "query", "proxy_url"})
_SAFE_TASK_HEADER_NAMES = frozenset({"accept-language", "if-modified-since", "if-none-match"})
_CHALLENGE_MARKERS = (
    b"captcha",
    b"cf-chl-",
    b"cloudflare turnstile",
    b"g-recaptcha",
    b"hcaptcha",
    b"verify you are human",
)


class RegionalSourceRecord(ScrapedRecord):
    data: dict[str, Any] = Field(
        description="Исходный ответ и transport metadata; это не canonical entity."
    )


@dataclass(frozen=True)
class RegionalFetchResponse:
    status: int
    url: str
    headers: dict[str, str]
    body: bytes


class RegionalFetcher(Protocol):
    async def fetch(
        self,
        *,
        profile: RegionalSourceProfile,
        params: dict[str, str],
        headers: dict[str, str],
        proxy_url: str | None,
    ) -> RegionalFetchResponse:
        ...


class AiohttpRegionalFetcher:
    """Ограниченный strict-TLS client только для одобренных catalog endpoints."""

    def __init__(self, *, timeout_seconds: float = 45.0) -> None:
        self.timeout_seconds = timeout_seconds

    async def fetch(
        self,
        *,
        profile: RegionalSourceProfile,
        params: dict[str, str],
        headers: dict[str, str],
        proxy_url: str | None,
    ) -> RegionalFetchResponse:
        if profile.endpoint_url is None:
            raise ParsingDataError("source profile has no automated endpoint")
        timeout = aiohttp.ClientTimeout(total=self.timeout_seconds)
        connector = None
        session_proxy = proxy_url
        if proxy_url and str(proxy_url).startswith("socks"):
            # aiohttp умеет только http-прокси; socks идёт через ProxyConnector
            from aiohttp_socks import ProxyConnector

            connector = ProxyConnector.from_url(proxy_url)
            session_proxy = None
        async with aiohttp.ClientSession(
            timeout=timeout,
            trust_env=False,
            auto_decompress=True,
            connector=connector,
        ) as session:
            response = await self._request(
                session,
                url=str(profile.endpoint_url),
                profile=profile,
                params=params,
                headers=headers,
                proxy_url=session_proxy,
            )
            if 300 <= response.status < 400:
                location = response.headers.get("Location") or response.headers.get("location")
                if not location:
                    raise ParsingDataError("source returned a redirect without Location")
                redirect_url = urljoin(str(response.url), location)
                self._validate_redirect(profile, redirect_url)
                response.release()
                response = await self._request(
                    session,
                    url=redirect_url,
                    profile=profile,
                    params={},
                    headers=headers,
                    proxy_url=proxy_url,
                )
                if 300 <= response.status < 400:
                    response.release()
                    raise ParsingDataError("source exceeded the one-hop redirect policy")
            try:
                body = await self._read_bounded(response, profile.max_response_bytes)
                return RegionalFetchResponse(
                    status=response.status,
                    url=str(response.url),
                    headers={str(key): str(value) for key, value in response.headers.items()},
                    body=body,
                )
            finally:
                response.release()

    async def _request(
        self,
        session: aiohttp.ClientSession,
        *,
        url: str,
        profile: RegionalSourceProfile,
        params: dict[str, str],
        headers: dict[str, str],
        proxy_url: str | None,
    ) -> aiohttp.ClientResponse:
        try:
            return await session.request(
                profile.method,
                url,
                params=params,
                headers=headers,
                proxy=proxy_url,
                allow_redirects=False,
                ssl=True,
            )
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            raise SessionDisconnectedError(f"regional source transport failed: {exc}") from exc

    @staticmethod
    async def _read_bounded(response: aiohttp.ClientResponse, limit: int) -> bytes:
        content_length = response.headers.get("Content-Length")
        if content_length and content_length.isdigit() and int(content_length) > limit:
            raise ParsingDataError(
                f"regional source response declares {content_length} bytes; limit is {limit}"
            )
        chunks: list[bytes] = []
        total = 0
        async for chunk in response.content.iter_chunked(64 * 1024):
            total += len(chunk)
            if total > limit:
                raise ParsingDataError(
                    f"regional source response exceeds the {limit}-byte profile limit"
                )
            chunks.append(chunk)
        return b"".join(chunks)

    @staticmethod
    def _validate_redirect(profile: RegionalSourceProfile, redirect_url: str) -> None:
        parsed = urlsplit(redirect_url)
        host = (parsed.hostname or "").lower().rstrip(".")
        endpoint_host = (
            urlsplit(str(profile.endpoint_url)).hostname or ""
        ).lower().rstrip(".")
        allowed = {endpoint_host, *profile.allow_redirect_hosts}
        if parsed.scheme.lower() != "https" or host not in allowed or parsed.username or parsed.password:
            raise ParsingDataError("source redirect leaves the reviewed HTTPS host set")


class RegionalSourceWorker(BaseScraperWorker[RegionalSourceRecord]):
    """Получаю официальный/лицензионный источник по неизменяемому ``source_id``.

    Worker декодирует только transport structure. Имена, identifiers, даты,
    языки, entities и межисточниковые совпадения остаются задачей downstream.
    """

    def __init__(
        self,
        parser_type: str,
        output_queue,
        *,
        result_model: type[RegionalSourceRecord],
        max_retries: int = 2,
        artifact_store=None,
        catalog: RegionalSourceCatalog | None = None,
        fetcher: RegionalFetcher | None = None,
    ) -> None:
        super().__init__(
            parser_type,
            output_queue,
            result_model=result_model,
            max_retries=max_retries,
            artifact_store=artifact_store,
        )
        catalog_dir = os.getenv("REGIONAL_SOURCE_CATALOG_DIR", "config/regional_sources")
        self.catalog = catalog or RegionalSourceCatalog.from_directory(catalog_dir)
        self.fetcher = fetcher or AiohttpRegionalFetcher()
        self._failure_snapshots: OrderedDict[str, ArtifactPayload] = OrderedDict()

    async def scrape(self, task: ScrapeTask) -> RegionalSourceRecord:
        self._validate_task_shape(task)
        source_id = task.payload.get("source_id")
        if not isinstance(source_id, str) or not source_id:
            raise ParsingDataError("payload.source_id is required")
        try:
            profile = self.catalog.active(source_id)
            profile.verify_task_target(task)
            query = profile.validated_query(task)
        except ValueError as exc:
            raise ParsingDataError(str(exc)) from exc

        headers = self._request_headers(task, profile)
        proxy_value = task.payload.get("proxy_url")
        proxy_url = proxy_value if isinstance(proxy_value, str) and proxy_value else None
        if proxy_url is not None:
            approved = approved_proxy_urls(
                http_proxy_url=os.getenv("TOOL_HTTP_PROXY_URL"),
                socks_proxy_url=os.getenv("TOOL_SOCKS_PROXY_URL"),
                additional_proxy_urls=os.getenv("TOOL_ADDITIONAL_ALLOWED_PROXY_URLS"),
            )
            if proxy_url not in approved:
                raise ParsingDataError("regional source proxy endpoint is not operator-approved")
        request_query = dict(query)
        if profile.access == SourceAccess.API_KEY and profile.auth_query_name is not None:
            assert profile.auth_query_env_var is not None
            secret = os.getenv(profile.auth_query_env_var)
            if not secret:
                raise ParsingDataError(
                    f"regional source credential {profile.auth_query_env_var} is not configured"
                )
            request_query[profile.auth_query_name] = secret
        response = await self.fetcher.fetch(
            profile=profile,
            params=request_query,
            headers=headers,
            proxy_url=proxy_url,
        )
        media_type = self._media_type(response.headers)
        if self._looks_like_challenge(response.status, media_type, response.body):
            self._remember_failure_snapshot(task, response, media_type)
            challenge_type = "rate_limit" if response.status == 429 else "captcha"
            raise AccessChallengeRequiredError(
                f"regional source {profile.source_id} returned an access challenge",
                source_id=profile.source_id,
                challenge_type=challenge_type,
            )
        self._validate_media_type(profile, media_type)
        if response.status >= 500:
            raise SessionDisconnectedError(
                f"regional source {profile.source_id} returned HTTP {response.status}"
            )
        if response.status < 200 or response.status >= 300:
            raise ParsingDataError(
                f"regional source {profile.source_id} returned HTTP {response.status}"
            )

        decoded = self._decode(profile.transport, response.body)
        artifacts = await self._capture_response_artifact(
            task=task,
            profile=profile,
            body=response.body,
            media_type=media_type,
        )
        now = datetime.now(UTC)
        safe_response_headers = self._safe_response_headers(response.headers)
        return RegionalSourceRecord(
            task_id=task.task_id,
            parser_type=task.parser_type,
            tenant_id=task.tenant_id,
            project_id=task.project_id,
            campaign_id=task.campaign_id,
            authorization_scope=task_guard_scope(task),
            correlation_id=task.correlation_id,
            source_url=profile.endpoint_url,
            scraped_at=now,
            data={
                "source": {
                    "source_id": profile.source_id,
                    "country_code": profile.country_code,
                    "region_codes": profile.region_codes,
                    "profile_revision": profile.profile_revision,
                },
                "response": {
                    "status": response.status,
                    "final_url": self._url_without_query(response.url),
                    "headers": safe_response_headers,
                    "media_type": media_type,
                    "size_bytes": len(response.body),
                    "sha256": hashlib.sha256(response.body).hexdigest(),
                },
                "document": decoded,
            },
            source_media_type=media_type,
            source_schema=profile.source_schema,
            tool_revision=profile.profile_revision,
            sensitivity=profile.sensitivity,
            retention_until=now + timedelta(days=profile.retention_days),
            artifacts=artifacts,
            acquisition_parameters={
                "source_id": profile.source_id,
                "country_code": profile.country_code,
                "region_codes": profile.region_codes,
                "profile_revision": profile.profile_revision,
                "catalog_revision": self.catalog.revision,
                "transport": profile.transport.value,
                "query": query,
            },
            metadata={
                "worker": self.__class__.__name__,
                "source_owner": profile.owner,
                "source_homepage": str(profile.homepage_url),
                "source_verified_at": profile.verified_at.isoformat(),
                "verification_urls": [str(url) for url in profile.verification_urls],
                "robots_policy": profile.robots_policy,
                "challenge_policy": profile.challenge_policy,
                "normalization_owner": "entity_extraction_layer",
                "transport_transforms": ["bounded_read", "structural_decode"],
            },
        )

    async def collect_failure_artifacts(
        self,
        task: ScrapeTask,
        exc: Exception,
    ) -> list[ArtifactPayload]:
        snapshot = self._failure_snapshots.pop(task.task_id, None)
        return [snapshot] if snapshot is not None else []

    @staticmethod
    def _validate_task_shape(task: ScrapeTask) -> None:
        unknown = sorted(set(task.payload) - _SAFE_TASK_PAYLOAD_KEYS)
        if unknown:
            raise ParsingDataError(f"unreviewed regional task payload fields: {unknown}")
        unsafe_headers = sorted(
            name for name in task.headers if name.lower() not in _SAFE_TASK_HEADER_NAMES
        )
        if unsafe_headers:
            raise ParsingDataError(f"unreviewed regional task headers: {unsafe_headers}")

    @staticmethod
    def _request_headers(
        task: ScrapeTask,
        profile: RegionalSourceProfile,
    ) -> dict[str, str]:
        headers = {
            "Accept": ", ".join(profile.content_types) if profile.content_types else "*/*",
            "User-Agent": os.getenv(
                "REGIONAL_SOURCE_USER_AGENT",
                "ScraperOrchestrationRegional/0.1",
            ),
        }
        for name, value in task.headers.items():
            headers[name] = value
        if profile.access == SourceAccess.API_KEY and profile.auth_header_name is not None:
            assert profile.auth_header_name is not None
            assert profile.auth_env_var is not None
            secret = os.getenv(profile.auth_env_var)
            if not secret:
                raise ParsingDataError(
                    f"regional source credential {profile.auth_env_var} is not configured"
                )
            headers[profile.auth_header_name] = secret
        return headers

    @staticmethod
    def _looks_like_challenge(status: int, media_type: str, body: bytes) -> bool:
        # 429 означает ограничение темпа источником, даже если ответ содержит JSON.
        # Голый 403 может означать истёкший ключ API, а 503 — сбой источника;
        # без признаков в ответе я не называю ни один из них CAPTCHA.
        if status == 429:
            return True
        if "html" not in media_type and not media_type.startswith("text/"):
            return False
        sample = body[:256_000].lower()
        return any(marker in sample for marker in _CHALLENGE_MARKERS)

    def _remember_failure_snapshot(
        self,
        task: ScrapeTask,
        response: RegionalFetchResponse,
        media_type: str,
    ) -> None:
        payload = ArtifactPayload(
            kind="regional_access_challenge",
            content=response.body[:256_000],
            content_type=media_type,
            extension=self._extension_for(media_type),
            sensitivity=DataSensitivity.RESTRICTED,
            original_size_bytes=len(response.body),
            truncated=len(response.body) > 256_000,
        )
        self._failure_snapshots[task.task_id] = payload
        self._failure_snapshots.move_to_end(task.task_id)
        while len(self._failure_snapshots) > 100:
            self._failure_snapshots.popitem(last=False)

    async def _capture_response_artifact(
        self,
        *,
        task: ScrapeTask,
        profile: RegionalSourceProfile,
        body: bytes,
        media_type: str,
    ):
        if self.artifact_store is None:
            if profile.transport in {
                SourceTransport.HTML,
                SourceTransport.XML,
                SourceTransport.RSS_ATOM,
                SourceTransport.BINARY,
            }:
                raise ParsingDataError(
                    "artifact storage is required for non-JSON regional sources"
                )
            return []
        return await self.artifact_store.capture_success(
            task=task,
            artifacts=[
                ArtifactPayload(
                    kind="regional_source_response",
                    content=body,
                    content_type=media_type,
                    extension=self._extension_for(media_type),
                    sensitivity=profile.sensitivity,
                )
            ],
        )

    @staticmethod
    def _decode(transport: SourceTransport, body: bytes) -> Any:
        if transport == SourceTransport.JSON_API:
            try:
                return json.loads(body)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ParsingDataError(f"invalid JSON response: {exc}") from exc
        if transport == SourceTransport.NDJSON:
            records: list[Any] = []
            try:
                for line in body.decode("utf-8-sig").splitlines():
                    if line.strip():
                        records.append(json.loads(line))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ParsingDataError(f"invalid NDJSON response: {exc}") from exc
            return records
        if transport == SourceTransport.CSV:
            try:
                text = body.decode("utf-8-sig")
                return list(csv.DictReader(io.StringIO(text)))
            except (UnicodeDecodeError, csv.Error) as exc:
                raise ParsingDataError(f"invalid CSV response: {exc}") from exc
        # Тело HTML/XML/RSS или двоичные данные побайтово остаются в хранилище артефактов.
        return {
            "artifact_only": True,
            "transport": transport.value,
        }

    @staticmethod
    def _media_type(headers: dict[str, str]) -> str:
        value = headers.get("Content-Type") or headers.get("content-type")
        return (value or "application/octet-stream").split(";", 1)[0].strip().lower()

    @staticmethod
    def _validate_media_type(profile: RegionalSourceProfile, media_type: str) -> None:
        if profile.content_types and media_type not in {
            value.split(";", 1)[0].strip().lower() for value in profile.content_types
        }:
            raise ParsingDataError(
                f"source returned unreviewed media type {media_type!r}"
            )

    @staticmethod
    def _safe_response_headers(headers: dict[str, str]) -> dict[str, str]:
        allowed = {
            "cache-control",
            "content-language",
            "content-length",
            "content-type",
            "date",
            "etag",
            "last-modified",
            "retry-after",
        }
        return {
            name.lower(): value
            for name, value in headers.items()
            if name.lower() in allowed
        }

    @staticmethod
    def _url_without_query(url: str) -> str:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if parsed.port is not None:
            host = f"{host}:{parsed.port}"
        return f"{parsed.scheme}://{host}{parsed.path}"

    @staticmethod
    def _extension_for(media_type: str) -> str:
        if "json" in media_type:
            return "json"
        if "csv" in media_type:
            return "csv"
        if "html" in media_type:
            return "html"
        if "xml" in media_type or "atom" in media_type or "rss" in media_type:
            return "xml"
        if media_type == "application/pdf":
            return "pdf"
        if "rtf" in media_type:
            return "rtf"
        if "zip" in media_type:
            return "zip"
        return "bin"
