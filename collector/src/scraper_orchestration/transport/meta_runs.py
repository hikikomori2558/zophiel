from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Protocol

import redis.asyncio as redis

from scraper_orchestration.core.meta_runs import MetaRunPhase, MetaRunState


UTC = timezone.utc


_CREATE_META_RUN_SCRIPT = """
if redis.call('EXISTS', KEYS[1]) == 1 then
  return {0, 'run_exists', ARGV[1]}
end
local existing = redis.call('GET', KEYS[2])
if existing then
  return {0, 'idempotency_exists', existing}
end
redis.call('HSET', KEYS[1], 'payload', ARGV[2], 'state_version', ARGV[3],
  'idempotency_key', ARGV[4])
redis.call('EXPIRE', KEYS[1], ARGV[6])
redis.call('SET', KEYS[2], ARGV[1], 'EX', ARGV[6])
if ARGV[5] == '' then
  redis.call('ZREM', KEYS[3], ARGV[1])
else
  redis.call('ZADD', KEYS[3], ARGV[5], ARGV[1])
end
return {1, 'created', ARGV[1]}
"""


_COMPARE_AND_SET_META_RUN_SCRIPT = """
if redis.call('EXISTS', KEYS[1]) == 0 then
  return {0, 'not_found', ''}
end
local current = tonumber(redis.call('HGET', KEYS[1], 'state_version'))
local expected = tonumber(ARGV[1])
local replacement = tonumber(ARGV[2])
if current ~= expected then
  return {0, 'version_conflict', tostring(current)}
end
if replacement ~= expected + 1 then
  return {0, 'invalid_replacement_version', tostring(current)}
end
local persisted_idempotency = redis.call('HGET', KEYS[1], 'idempotency_key')
if persisted_idempotency ~= ARGV[4] then
  return {0, 'identity_conflict', tostring(current)}
end
redis.call('HSET', KEYS[1], 'payload', ARGV[3], 'state_version', ARGV[2])
redis.call('EXPIRE', KEYS[1], ARGV[6])
redis.call('SET', KEYS[3], ARGV[7], 'EX', ARGV[6])
if ARGV[5] == '' then
  redis.call('ZREM', KEYS[2], ARGV[7])
else
  redis.call('ZADD', KEYS[2], ARGV[5], ARGV[7])
end
return {1, 'updated', ARGV[2]}
"""


class MetaRunStoreError(RuntimeError):
    """Базовая ошибка операций с устойчивым состоянием meta-run."""


class MetaRunAlreadyExists(MetaRunStoreError):
    def __init__(self, run_id: str) -> None:
        super().__init__(f"meta-run {run_id!r} already exists")
        self.run_id = run_id


class MetaRunIdempotencyConflict(MetaRunStoreError):
    def __init__(self, idempotency_key: str, existing_run_id: str) -> None:
        super().__init__(
            f"idempotency key already belongs to meta-run {existing_run_id!r}"
        )
        self.idempotency_key = idempotency_key
        self.existing_run_id = existing_run_id


class MetaRunNotFound(MetaRunStoreError):
    def __init__(self, run_id: str) -> None:
        super().__init__(f"meta-run {run_id!r} does not exist")
        self.run_id = run_id


class MetaRunVersionConflict(MetaRunStoreError):
    def __init__(self, run_id: str, expected_version: int, actual_version: int) -> None:
        super().__init__(
            f"meta-run {run_id!r} CAS conflict: expected version "
            f"{expected_version}, found {actual_version}"
        )
        self.run_id = run_id
        self.expected_version = expected_version
        self.actual_version = actual_version


class MetaRunStore(Protocol):
    async def create(self, state: MetaRunState) -> MetaRunState: ...

    async def get(self, run_id: str) -> MetaRunState | None: ...

    async def get_by_idempotency_key(self, idempotency_key: str) -> MetaRunState | None: ...

    async def compare_and_set(
        self,
        state: MetaRunState,
        *,
        expected_version: int,
    ) -> MetaRunState: ...

    async def list_due(
        self,
        *,
        now: datetime | None = None,
        limit: int = 100,
    ) -> list[MetaRunState]: ...


def _validated_initial_state(state: MetaRunState) -> MetaRunState:
    validated = MetaRunState.model_validate(state.model_dump(mode="python"))
    if validated.state_version != 1 or validated.phase != MetaRunPhase.SUBMITTING:
        raise ValueError("new meta-runs must start at SUBMITTING with state_version=1")
    return validated


def _utc_timestamp(value: datetime | None) -> float:
    timestamp = value or datetime.now(UTC)
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("meta-run store timestamps must be timezone-aware")
    return timestamp.astimezone(UTC).timestamp()


def _due_score(state: MetaRunState) -> str:
    if state.next_poll_at is None or state.is_terminal:
        return ""
    return str(state.next_poll_at.timestamp())


class InMemoryMetaRunStore:
    """Детерминированное хранилище для unit tests и локальных симуляций controller."""

    def __init__(self) -> None:
        self._states: dict[str, MetaRunState] = {}
        self._idempotency_index: dict[str, str] = {}
        self._lock = asyncio.Lock()

    async def create(self, state: MetaRunState) -> MetaRunState:
        candidate = _validated_initial_state(state)
        async with self._lock:
            if candidate.run_id in self._states:
                raise MetaRunAlreadyExists(candidate.run_id)
            existing = self._idempotency_index.get(candidate.idempotency_key)
            if existing is not None:
                raise MetaRunIdempotencyConflict(candidate.idempotency_key, existing)
            self._states[candidate.run_id] = candidate
            self._idempotency_index[candidate.idempotency_key] = candidate.run_id
            return candidate

    async def get(self, run_id: str) -> MetaRunState | None:
        async with self._lock:
            return self._states.get(run_id)

    async def get_by_idempotency_key(self, idempotency_key: str) -> MetaRunState | None:
        async with self._lock:
            run_id = self._idempotency_index.get(idempotency_key)
            return self._states.get(run_id) if run_id is not None else None

    async def compare_and_set(
        self,
        state: MetaRunState,
        *,
        expected_version: int,
    ) -> MetaRunState:
        candidate = MetaRunState.model_validate(state.model_dump(mode="python"))
        async with self._lock:
            current = self._states.get(candidate.run_id)
            if current is None:
                raise MetaRunNotFound(candidate.run_id)
            if current.state_version != expected_version:
                raise MetaRunVersionConflict(
                    candidate.run_id,
                    expected_version,
                    current.state_version,
                )
            current.validate_successor(candidate)
            self._states[candidate.run_id] = candidate
            return candidate

    async def list_due(
        self,
        *,
        now: datetime | None = None,
        limit: int = 100,
    ) -> list[MetaRunState]:
        if limit < 1:
            raise ValueError("limit must be positive")
        due_at = _utc_timestamp(now)
        async with self._lock:
            states = [
                state
                for state in self._states.values()
                if not state.is_terminal
                and state.next_poll_at is not None
                and state.next_poll_at.timestamp() <= due_at
            ]
            return sorted(states, key=lambda state: (state.next_poll_at, state.run_id))[:limit]


class RedisMetaRunStore:
    """CAS-хранилище в Redis с idempotency index и устойчивым due ZSET."""

    def __init__(
        self,
        redis_client: redis.Redis,
        *,
        namespace: str = "scraper:meta-runs",
        state_ttl_seconds: int = 30 * 24 * 60 * 60,
    ) -> None:
        if state_ttl_seconds < 60:
            raise ValueError("state_ttl_seconds must be at least 60")
        normalized_namespace = namespace.strip(":")
        if not normalized_namespace:
            raise ValueError("namespace must not be empty")
        self.redis = redis_client
        self.namespace = normalized_namespace
        self.state_ttl_seconds = state_ttl_seconds
        self.due_zset = f"{self.namespace}:due"

    async def create(self, state: MetaRunState) -> MetaRunState:
        candidate = _validated_initial_state(state)
        result = await self.redis.eval(
            _CREATE_META_RUN_SCRIPT,
            3,
            self._run_key(candidate.run_id),
            self._idempotency_key(candidate.idempotency_key),
            self.due_zset,
            candidate.run_id,
            candidate.model_dump_json(),
            candidate.state_version,
            candidate.idempotency_key,
            _due_score(candidate),
            self.state_ttl_seconds,
        )
        ok, reason, detail = self._script_result(result)
        if ok:
            return candidate
        if reason == "run_exists":
            raise MetaRunAlreadyExists(candidate.run_id)
        if reason == "idempotency_exists":
            raise MetaRunIdempotencyConflict(candidate.idempotency_key, detail)
        raise MetaRunStoreError(f"unexpected Redis create result: {reason}")

    async def get(self, run_id: str) -> MetaRunState | None:
        payload = await self.redis.hget(self._run_key(run_id), "payload")
        if payload is None:
            return None
        return MetaRunState.model_validate_json(self._text(payload))

    async def get_by_idempotency_key(self, idempotency_key: str) -> MetaRunState | None:
        run_id = await self.redis.get(self._idempotency_key(idempotency_key))
        if run_id is None:
            return None
        normalized_run_id = self._text(run_id)
        state = await self.get(normalized_run_id)
        if state is None:
            await self.redis.delete(self._idempotency_key(idempotency_key))
        return state

    async def compare_and_set(
        self,
        state: MetaRunState,
        *,
        expected_version: int,
    ) -> MetaRunState:
        candidate = MetaRunState.model_validate(state.model_dump(mode="python"))
        current = await self.get(candidate.run_id)
        if current is None:
            raise MetaRunNotFound(candidate.run_id)
        if current.state_version != expected_version:
            raise MetaRunVersionConflict(
                candidate.run_id,
                expected_version,
                current.state_version,
            )
        current.validate_successor(candidate)

        result = await self.redis.eval(
            _COMPARE_AND_SET_META_RUN_SCRIPT,
            3,
            self._run_key(candidate.run_id),
            self.due_zset,
            self._idempotency_key(candidate.idempotency_key),
            expected_version,
            candidate.state_version,
            candidate.model_dump_json(),
            candidate.idempotency_key,
            _due_score(candidate),
            self.state_ttl_seconds,
            candidate.run_id,
        )
        ok, reason, detail = self._script_result(result)
        if ok:
            return candidate
        if reason == "not_found":
            raise MetaRunNotFound(candidate.run_id)
        if reason == "version_conflict":
            raise MetaRunVersionConflict(candidate.run_id, expected_version, int(detail))
        if reason in {"invalid_replacement_version", "identity_conflict"}:
            raise MetaRunStoreError(f"Redis rejected meta-run replacement: {reason}")
        raise MetaRunStoreError(f"unexpected Redis CAS result: {reason}")

    async def list_due(
        self,
        *,
        now: datetime | None = None,
        limit: int = 100,
    ) -> list[MetaRunState]:
        if limit < 1:
            raise ValueError("limit must be positive")
        due_at = _utc_timestamp(now)
        run_ids = await self.redis.zrangebyscore(
            self.due_zset,
            min="-inf",
            max=due_at,
            start=0,
            num=limit,
        )
        states: list[MetaRunState] = []
        stale_ids: list[str] = []
        for raw_run_id in run_ids:
            run_id = self._text(raw_run_id)
            state = await self.get(run_id)
            if (
                state is None
                or state.is_terminal
                or state.next_poll_at is None
                or state.next_poll_at.timestamp() > due_at
            ):
                stale_ids.append(run_id)
                continue
            states.append(state)
        if stale_ids:
            await self.redis.zrem(self.due_zset, *stale_ids)
        return sorted(states, key=lambda state: (state.next_poll_at, state.run_id))

    def _run_key(self, run_id: str) -> str:
        return f"{self.namespace}:run:{run_id}"

    def _idempotency_key(self, idempotency_key: str) -> str:
        return f"{self.namespace}:idempotency:{idempotency_key}"

    @classmethod
    def _script_result(cls, result) -> tuple[bool, str, str]:
        if not isinstance(result, (list, tuple)) or len(result) < 3:
            raise MetaRunStoreError("Redis script returned a malformed result")
        return bool(int(result[0])), cls._text(result[1]), cls._text(result[2])

    @staticmethod
    def _text(value) -> str:
        return value.decode("utf-8") if isinstance(value, bytes) else str(value)
