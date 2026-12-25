from __future__ import annotations

from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from scraper_orchestration.core.contracts import (
    AccessChallenge,
    ProxyMode,
    RawObservationEnvelope,
    ScrapeTask,
    ScrapedRecord,
)


def test_scrape_task_defaults_are_runtime_ready() -> None:
    task = ScrapeTask(target_url="https://example.com", parser_type="company_profile")

    assert task.schema_version == 1
    assert task.attempt == 1
    assert task.max_attempts == 3
    assert task.proxy_mode == ProxyMode.STATELESS
    assert task.proxy_session_id is None
    assert task.task_id


def test_scrape_task_accepts_sticky_proxy_session() -> None:
    task = ScrapeTask(
        target_url="https://example.com",
        parser_type="company_profile",
        proxy_mode=ProxyMode.STICKY,
        proxy_session_id="session_abc",
    )

    assert task.proxy_mode == ProxyMode.STICKY
    assert task.proxy_session_id == "session_abc"


@pytest.mark.parametrize(
    "target_url",
    [
        "https://user@example.com/path",
        "https://user:password@example.com/path",
    ],
)
def test_scrape_task_rejects_url_userinfo(target_url: str) -> None:
    with pytest.raises(ValidationError, match="must not contain username or password"):
        ScrapeTask(target_url=target_url, parser_type="company_profile")


def test_scrape_task_rejects_unknown_schema_version() -> None:
    with pytest.raises(ValidationError):
        ScrapeTask(
            schema_version=2,
            target_url="https://example.com",
            parser_type="company_profile",
        )


@pytest.mark.parametrize(
    ("model", "payload"),
    [
        (
            ScrapedRecord,
            {
                "task_id": "task-1",
                "parser_type": "regional_source",
                "source_url": "https://example.com/source",
                "scraped_at": "2026-07-14T12:00:00",
                "data": {"native": True},
            },
        ),
        (
            RawObservationEnvelope,
            {
                "task_id": "task-1",
                "parser_type": "regional_source",
                "source_url": "https://example.com/source",
                "observed_at": "2026-07-14T12:00:00",
                "raw_data": {"native": True},
            },
        ),
    ],
)
def test_boundary_contracts_reject_naive_timestamps(model, payload) -> None:
    with pytest.raises(ValidationError, match="must include a timezone"):
        model.model_validate(payload)


def test_access_challenge_rejects_naive_timestamps() -> None:
    task = ScrapeTask(
        target_url="https://example.com/source",
        parser_type="regional_source",
    )

    with pytest.raises(ValidationError, match="must include a timezone"):
        AccessChallenge(
            task=task,
            reason="captcha",
            detected_at=datetime(2026, 7, 14, 12, 0),
            expires_at=datetime(2026, 7, 14, 13, 0, tzinfo=timezone.utc),
        )
