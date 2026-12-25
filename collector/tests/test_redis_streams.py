from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from scraper_orchestration.core.contracts import AccessChallenge, ScrapeTask
from scraper_orchestration.transport.scripts import MOVE_TO_STREAM_AND_ACK_SCRIPT
from scraper_orchestration.transport.redis_streams import RedisStreamsBroker


UTC = timezone.utc


def _broker(*, access_challenge_maxlen: int | None = 10_000) -> RedisStreamsBroker:
    return RedisStreamsBroker(
        redis_url="redis://localhost:6379/0",
        task_stream="scraper:tasks",
        group_name="scraper-workers",
        consumer_name="test-worker",
        dlq_stream="scraper:dlq",
        failed_stream="scraper:failed",
        malformed_stream="scraper:malformed",
        audit_stream="scraper:audit",
        frontier_zset="scraper:frontier",
        expired_stream="scraper:expired",
        retry_zset="scraper:retry",
        access_challenge_stream="scraper:access-challenges",
        access_challenge_maxlen=access_challenge_maxlen,
    )


def test_parse_task_payload_requires_payload_field() -> None:
    with pytest.raises(ValueError):
        RedisStreamsBroker._parse_task_payload({})


def test_parse_task_payload_decodes_scrape_task() -> None:
    task = RedisStreamsBroker._parse_task_payload(
        {"payload": '{"target_url":"https://example.com","parser_type":"company_profile"}'}
    )

    assert task.parser_type == "company_profile"
    assert str(task.target_url) == "https://example.com/"


def test_dedupe_key_is_namespaced() -> None:
    assert RedisStreamsBroker._dedupe_key("company:example") == (
        "scraper:dedupe:company:example"
    )


def test_unsafe_challenge_resume_entrypoint_is_not_exposed() -> None:
    assert not hasattr(RedisStreamsBroker, "resume_access_challenge")


@pytest.mark.asyncio
async def test_read_access_challenges_deletes_expired_entries() -> None:
    now = datetime.now(UTC)
    task = ScrapeTask(
        target_url="https://example.com/source",
        parser_type="regional_source",
    )
    live = AccessChallenge(
        task=task,
        reason="captcha",
        detected_at=now,
        expires_at=now + timedelta(hours=1),
    )
    expired = AccessChallenge(
        task=task,
        reason="captcha",
        detected_at=now - timedelta(hours=2),
        expires_at=now - timedelta(hours=1),
    )

    class FakeRedis:
        deleted: list[tuple[str, ...]] = []

        async def xrevrange(self, _stream: str, *, count: int):
            assert count == 50
            return [
                ("2-0", {"payload": live.model_dump_json()}),
                ("1-0", {"payload": expired.model_dump_json()}),
            ]

        async def xdel(self, stream: str, *message_ids: str) -> None:
            self.deleted.append((stream, *message_ids))

    broker = _broker()
    client = FakeRedis()
    broker._client = client  # type: ignore[assignment]

    entries = await broker.read_access_challenges()

    assert [entry.stream_message_id for entry in entries] == ["2-0"]
    assert client.deleted == [("scraper:access-challenges", "1-0")]


@pytest.mark.asyncio
async def test_park_access_challenge_applies_stream_maxlen_atomically() -> None:
    now = datetime.now(UTC)
    task = ScrapeTask(
        target_url="https://example.com/source",
        parser_type="regional_source",
    )
    challenge = AccessChallenge(
        task=task,
        reason="captcha",
        detected_at=now,
        expires_at=now + timedelta(hours=1),
    )

    class FakeRedis:
        call: tuple[object, ...] | None = None

        async def eval(self, *args: object) -> int:
            self.call = args
            return 1

    broker = _broker(access_challenge_maxlen=321)
    client = FakeRedis()
    broker._client = client  # type: ignore[assignment]

    await broker.park_access_challenge(message_id="10-0", challenge=challenge)

    assert client.call is not None
    assert client.call[0] == MOVE_TO_STREAM_AND_ACK_SCRIPT
    assert client.call[-2:] == ("321", "true")
