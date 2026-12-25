from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from scraper_orchestration.core.contracts import DataSensitivity, ScrapeTask
from scraper_orchestration.core.exceptions import AntibotBlockedError, ParsingDataError
from scraper_orchestration.core.tool_policy import policy_for_parser
from scraper_orchestration.parsers.regional_source import (
    RegionalFetchResponse,
    RegionalSourceRecord,
    RegionalSourceWorker,
)
from scraper_orchestration.regional.catalog import (
    RegionalSourceCatalog,
    RegionalSourceProfile,
)
from scraper_orchestration.storage.artifacts import LocalArtifactStore


def _profile(**updates) -> RegionalSourceProfile:
    payload = {
        "schema_version": 1,
        "profile_revision": "v1",
        "source_id": "ua_test_registry",
        "country_code": "UA",
        "region_codes": ["UA80"],
        "title": "Official test registry",
        "owner": "Test Ministry",
        "homepage_url": "https://registry.example.gov.ua/",
        "endpoint_url": "https://registry.example.gov.ua/api/v1/search",
        "transport": "json_api",
        "run_state": "active",
        "access": "public",
        "automated_collection_allowed": True,
        "robots_policy": "api_or_dataset",
        "query_parameters": [
            {
                "name": "company_code",
                "wire_name": "code",
                "required": True,
                "pattern": r"^\d{8}$",
            },
            {
                "name": "page",
                "wire_name": "page",
                "kind": "integer",
                "min_value": 1,
                "max_value": 100,
            },
        ],
        "content_types": ["application/json"],
        "languages": ["uk"],
        "data_classes": ["organization"],
        "source_schema": "ua.test-registry.raw/v1",
        "sensitivity": "restricted",
        "retention_days": 30,
        "verified_at": "2026-07-14",
        "verification_urls": ["https://registry.example.gov.ua/api-docs"],
    }
    payload.update(updates)
    return RegionalSourceProfile.model_validate(payload)


class FakeFetcher:
    def __init__(self, response: RegionalFetchResponse) -> None:
        self.response = response
        self.calls: list[dict] = []

    async def fetch(self, **kwargs) -> RegionalFetchResponse:
        self.calls.append(kwargs)
        return self.response


def _task(**updates) -> ScrapeTask:
    payload = {
        "target_url": "https://registry.example.gov.ua/api/v1/search",
        "parser_type": "regional_source",
        "tenant_id": "tenant-a",
        "payload": {
            "source_id": "ua_test_registry",
            "query": {"company_code": "12345678", "page": 2},
        },
    }
    payload.update(updates)
    return ScrapeTask(**payload)


def test_active_profile_requires_reviewed_automation_contract() -> None:
    with pytest.raises(ValidationError, match="active source must allow"):
        _profile(automated_collection_allowed=False)


def test_source_only_profile_can_record_unwired_authorized_source() -> None:
    profile = _profile(
        endpoint_url=None,
        run_state="source_only",
        access="authorized_session",
        automated_collection_allowed=False,
        robots_policy="operator_review_required",
    )

    assert profile.auth_header_name is None
    assert profile.auth_env_var is None


def test_json_query_template_escapes_values_instead_of_accepting_raw_dsl() -> None:
    profile = _profile(
        query_parameters=[
            {
                "name": "company_code",
                "wire_name": "source",
                "required": True,
                "pattern": r"^\d{8}$",
                "json_template": '{"size":1,"query":{"term":{"code":{value}}}}',
            }
        ]
    )

    assert profile.validated_query(
        _task(payload={
            "source_id": "ua_test_registry",
            "query": {"company_code": "12345678"},
        })
    ) == {"source": '{"size":1,"query":{"term":{"code":"12345678"}}}'}


def test_catalog_load_is_deterministic_and_rejects_duplicates(tmp_path: Path) -> None:
    profile = _profile()
    (tmp_path / "ua.json").write_text(
        json.dumps([profile.model_dump(mode="json")]),
        encoding="utf-8",
    )
    first = RegionalSourceCatalog.from_directory(tmp_path)
    second = RegionalSourceCatalog.from_directory(tmp_path)

    assert first.revision == second.revision
    assert first.active("ua_test_registry").country_code == "UA"

    with pytest.raises(ValueError, match="duplicate"):
        RegionalSourceCatalog([profile, profile])


def test_profile_rejects_unreviewed_query_and_target() -> None:
    profile = _profile()
    with pytest.raises(ValueError, match="unreviewed query"):
        profile.validated_query(
            _task(payload={
                "source_id": "ua_test_registry",
                "query": {"company_code": "12345678", "admin": "true"},
            })
        )
    with pytest.raises(ValueError, match="reviewed profile endpoint"):
        profile.verify_task_target(
            _task(target_url="https://registry.example.gov.ua/api/v1/other")
        )


@pytest.mark.asyncio
async def test_worker_preserves_native_data_and_provenance(tmp_path: Path) -> None:
    body = json.dumps(
        {
            "name": "  ТОВ   Джерело  ",
            "edrpou": "12345678",
            "date": "14.07.2026",
        },
        ensure_ascii=False,
    ).encode()
    fetcher = FakeFetcher(
        RegionalFetchResponse(
            status=200,
            url="https://registry.example.gov.ua/api/v1/search?code=12345678&page=2",
            headers={"Content-Type": "application/json; charset=utf-8", "ETag": '"v1"'},
            body=body,
        )
    )
    worker = RegionalSourceWorker(
        "regional_source",
        object(),  # type: ignore[arg-type]
        result_model=RegionalSourceRecord,
        max_retries=0,
        artifact_store=LocalArtifactStore(root_path=str(tmp_path)),
        catalog=RegionalSourceCatalog([_profile()]),
        fetcher=fetcher,
    )

    record = await worker.scrape(_task())

    assert record.data["document"]["name"] == "  ТОВ   Джерело  "
    assert record.data["document"]["date"] == "14.07.2026"
    assert record.normalization_state.value == "raw"
    assert record.sensitivity is DataSensitivity.RESTRICTED
    assert record.acquisition_parameters["query"] == {"code": "12345678", "page": "2"}
    assert record.metadata["normalization_owner"] == "entity_extraction_layer"
    assert record.data["response"]["final_url"].endswith("/api/v1/search")
    assert len(record.artifacts) == 1
    assert fetcher.calls[0]["params"] == {"code": "12345678", "page": "2"}


@pytest.mark.asyncio
async def test_worker_fails_closed_on_challenge_and_retains_bounded_evidence() -> None:
    fetcher = FakeFetcher(
        RegionalFetchResponse(
            status=403,
            url="https://registry.example.gov.ua/api/v1/search",
            headers={"Content-Type": "text/html"},
            body=b"<html><title>Verify you are human</title><div>CAPTCHA</div></html>",
        )
    )
    # API по-прежнему должен вернуть JSON, но страница challenge обычно переключается
    # на HTML. Поэтому я классифицирую challenge до отказа по типу содержимого.
    profile = _profile()
    worker = RegionalSourceWorker(
        "regional_source",
        object(),  # type: ignore[arg-type]
        result_model=RegionalSourceRecord,
        max_retries=0,
        catalog=RegionalSourceCatalog([profile]),
        fetcher=fetcher,
    )
    task = _task()

    with pytest.raises(AntibotBlockedError):
        await worker.scrape(task)
    artifacts = await worker.collect_failure_artifacts(task, RuntimeError("blocked"))

    assert len(artifacts) == 1
    assert artifacts[0].kind == "regional_access_challenge"
    assert b"CAPTCHA" in artifacts[0].content


@pytest.mark.asyncio
async def test_worker_does_not_misclassify_json_403_as_captcha() -> None:
    fetcher = FakeFetcher(
        RegionalFetchResponse(
            status=403,
            url="https://registry.example.gov.ua/api/v1/search",
            headers={"Content-Type": "application/json"},
            body=b'{"error":"API key is required","status":"403"}',
        )
    )
    worker = RegionalSourceWorker(
        "regional_source",
        object(),  # type: ignore[arg-type]
        result_model=RegionalSourceRecord,
        max_retries=0,
        catalog=RegionalSourceCatalog([_profile()]),
        fetcher=fetcher,
    )
    task = _task()

    with pytest.raises(ParsingDataError, match="HTTP 403"):
        await worker.scrape(task)

    assert await worker.collect_failure_artifacts(task, RuntimeError("forbidden")) == []


@pytest.mark.asyncio
async def test_worker_rejects_task_supplied_execution_controls() -> None:
    worker = RegionalSourceWorker(
        "regional_source",
        object(),  # type: ignore[arg-type]
        result_model=RegionalSourceRecord,
        max_retries=0,
        catalog=RegionalSourceCatalog([_profile()]),
        fetcher=FakeFetcher(
            RegionalFetchResponse(
                status=200,
                url="https://registry.example.gov.ua/api/v1/search",
                headers={"Content-Type": "application/json"},
                body=b"{}",
            )
        ),
    )
    task = _task(
        payload={
            "source_id": "ua_test_registry",
            "query": {"company_code": "12345678"},
            "endpoint_url": "https://attacker.test/",
        }
    )

    with pytest.raises(ParsingDataError, match="unreviewed regional task payload"):
        await worker.scrape(task)


@pytest.mark.asyncio
async def test_worker_rejects_unapproved_proxy_from_direct_redis_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TOOL_HTTP_PROXY_URL", "http://approved-proxy.test:8080")
    worker = RegionalSourceWorker(
        "regional_source",
        object(),  # type: ignore[arg-type]
        result_model=RegionalSourceRecord,
        max_retries=0,
        catalog=RegionalSourceCatalog([_profile()]),
        fetcher=FakeFetcher(
            RegionalFetchResponse(
                status=200,
                url="https://registry.example.gov.ua/api/v1/search",
                headers={"Content-Type": "application/json"},
                body=b"{}",
            )
        ),
    )
    task = _task(
        payload={
            "source_id": "ua_test_registry",
            "query": {"company_code": "12345678"},
            "proxy_url": "http://unapproved-proxy.test:8080",
        }
    )

    with pytest.raises(ParsingDataError, match="not operator-approved"):
        await worker.scrape(task)


def test_regional_source_policy_is_passive_but_proxy_capable() -> None:
    policy = policy_for_parser("regional_source")

    assert policy.active_scan is False
    assert policy.proxy_required is False
    assert policy.default_proxy.value == "http"


def test_repository_catalog_covers_requested_countries_and_fails_closed() -> None:
    root = Path(__file__).resolve().parents[1] / "config" / "regional_sources"
    catalog = RegionalSourceCatalog.from_directory(root)
    profiles = catalog.profiles()

    assert {profile.country_code for profile in profiles} == {
        "AF",
        "AM",
        "AZ",
        "BY",
        "GE",
        "IR",
        "KG",
        "KZ",
        "MD",
        "TJ",
        "UA",
        "UZ",
    }
    assert len(profiles) >= 40
    assert all(profile.challenge_policy == "fail_closed" for profile in profiles)
    assert all(
        profile.endpoint_url is not None and profile.automated_collection_allowed
        for profile in profiles
        if profile.run_state.value == "active"
    )


def test_repository_active_profiles_are_narrow_reviewed_machine_contracts() -> None:
    root = Path(__file__).resolve().parents[1] / "config" / "regional_sources"
    catalog = RegionalSourceCatalog.from_directory(root)
    active = {profile.source_id: profile for profile in catalog.profiles() if profile.run_state.value == "active"}

    assert set(active) == {
        "kg_open_data_catalog",
        "kz_legal_entities_open_data",
        "ua_data_gov_dataset_metadata",
        "ua_nazk_declarations",
        "ua_prozorro_tender_feed",
    }
    assert all(profile.method == "GET" for profile in active.values())
    assert all(str(profile.endpoint_url).startswith("https://") for profile in active.values())
