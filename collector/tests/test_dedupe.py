from __future__ import annotations

from scraper_orchestration.core.contracts import ScrapeTask
from scraper_orchestration.core.dedupe import canonical_task_dedupe_key


def test_canonical_task_dedupe_key_uses_explicit_key() -> None:
    task = ScrapeTask(
        target_url="https://example.com/a",
        parser_type="company_profile",
        dedupe_key="explicit",
    )

    key = canonical_task_dedupe_key(task)

    assert key.startswith("v2-")
    assert "explicit" not in key


def test_canonical_task_dedupe_key_is_stable_for_same_task_shape() -> None:
    first = ScrapeTask(
        target_url="https://example.com/a/",
        parser_type="company_profile",
        payload={"b": 2, "a": 1},
    )
    second = ScrapeTask(
        target_url="https://example.com/a",
        parser_type="company_profile",
        payload={"a": 1, "b": 2},
    )

    assert canonical_task_dedupe_key(first) == canonical_task_dedupe_key(second)


def test_explicit_dedupe_key_is_tenant_and_parser_scoped() -> None:
    common = {
        "target_url": "https://example.com/a",
        "dedupe_key": "email-or-other-sensitive-value",
    }
    first = ScrapeTask(parser_type="company_profile", tenant_id="tenant-a", **common)
    other_tenant = ScrapeTask(
        parser_type="company_profile",
        tenant_id="tenant-b",
        **common,
    )
    other_parser = ScrapeTask(
        parser_type="nuclei_scan",
        tenant_id="tenant-a",
        **common,
    )

    keys = {
        canonical_task_dedupe_key(first),
        canonical_task_dedupe_key(other_tenant),
        canonical_task_dedupe_key(other_parser),
    }
    assert len(keys) == 3
    assert all("email-or-other-sensitive-value" not in key for key in keys)
