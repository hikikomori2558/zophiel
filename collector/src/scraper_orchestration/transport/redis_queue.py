from __future__ import annotations

import hashlib
import json
from typing import Any

import redis.asyncio as redis
from pydantic import BaseModel

from scraper_orchestration.core.contracts import ScrapedRecord


PUBLISH_STREAM_WITH_DEDUPE_SCRIPT = """
if redis.call('EXISTS', KEYS[1]) == 1 then
  return 0
end
local maxlen = tonumber(ARGV[2])
local result
if maxlen and maxlen > 0 then
  result = redis.call('XADD', KEYS[2], 'MAXLEN', '~', maxlen, '*', unpack(ARGV, 3))
else
  result = redis.call('XADD', KEYS[2], '*', unpack(ARGV, 3))
end
redis.call('SET', KEYS[1], '1', 'EX', ARGV[1])
return result
"""

PUBLISH_LIST_WITH_DEDUPE_SCRIPT = """
if redis.call('EXISTS', KEYS[1]) == 1 then
  return 0
end
local result = redis.call('RPUSH', KEYS[2], ARGV[2])
redis.call('SET', KEYS[1], '1', 'EX', ARGV[1])
return result
"""


class RedisOutputQueue:
    def __init__(
        self,
        redis_url: str,
        queue_name: str,
        mode: str = "streams",
        *,
        result_dedupe_ttl_seconds: int | None = 604_800,
        stream_maxlen: int | None = 100_000,
    ) -> None:
        if mode not in {"streams", "lists"}:
            raise ValueError("Redis output mode must be 'streams' or 'lists'.")
        self.redis_url = redis_url
        self.queue_name = queue_name
        self.mode = mode
        self.result_dedupe_ttl_seconds = result_dedupe_ttl_seconds
        self.stream_maxlen = stream_maxlen
        self._client: redis.Redis | None = None

    async def connect(self) -> None:
        self._client = redis.from_url(self.redis_url, decode_responses=True)
        await self._client.ping()

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def publish(self, record: BaseModel | dict[str, Any]) -> str | int:
        client = self._require_client()
        payload = self._json_payload(record)
        dedupe_key = self._result_dedupe_key(record)
        if dedupe_key and self.result_dedupe_ttl_seconds:
            if self.mode == "streams":
                fields = self._stream_fields(record, payload)
                flattened_fields = [
                    item
                    for field, value in fields.items()
                    for item in (field, value)
                ]
                return await client.eval(
                    PUBLISH_STREAM_WITH_DEDUPE_SCRIPT,
                    2,
                    dedupe_key,
                    self.queue_name,
                    int(self.result_dedupe_ttl_seconds),
                    int(self.stream_maxlen or 0),
                    *flattened_fields,
                )
            return await client.eval(
                PUBLISH_LIST_WITH_DEDUPE_SCRIPT,
                2,
                dedupe_key,
                self.queue_name,
                int(self.result_dedupe_ttl_seconds),
                payload,
            )
        if self.mode == "streams":
            trim_options = (
                {"maxlen": self.stream_maxlen, "approximate": True}
                if self.stream_maxlen is not None
                else {}
            )
            return await client.xadd(
                self.queue_name,
                self._stream_fields(record, payload),
                **trim_options,
            )
        return await client.rpush(self.queue_name, payload)

    def _require_client(self) -> redis.Redis:
        if self._client is None:
            raise RuntimeError("RedisOutputQueue.connect() must be called before publish().")
        return self._client

    @staticmethod
    def _json_payload(record: BaseModel | dict[str, Any]) -> str:
        if isinstance(record, BaseModel):
            return record.model_dump_json()
        return json.dumps(record, ensure_ascii=False, default=str)

    @staticmethod
    def _result_dedupe_key(record: BaseModel | dict[str, Any]) -> str | None:
        if isinstance(record, ScrapedRecord):
            observation_id = record.to_raw_observation().observation_id
            identity = {
                "tenant_id": record.tenant_id,
                "task_id": record.task_id,
                "observation_id": observation_id,
            }
            return RedisOutputQueue._hashed_result_dedupe_key(identity)
        task_id = getattr(record, "task_id", None)
        if task_id is None and isinstance(record, dict):
            task_id = record.get("task_id")
        if not task_id:
            return None
        tenant_id = getattr(record, "tenant_id", None)
        content_identity = getattr(record, "observation_id", None)
        if isinstance(record, dict):
            tenant_id = record.get("tenant_id", tenant_id)
            content_identity = record.get(
                "observation_id",
                record.get("content_hash", content_identity),
            )
        identity = {
            "tenant_id": tenant_id or "_unspecified",
            "task_id": str(task_id),
            "content_identity": content_identity,
        }
        return RedisOutputQueue._hashed_result_dedupe_key(identity)

    @staticmethod
    def _hashed_result_dedupe_key(identity: dict[str, Any]) -> str:
        token = hashlib.sha256(
            json.dumps(
                identity,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            ).encode("utf-8")
        ).hexdigest()
        return f"scraper:result:published:v2:{token}"

    @staticmethod
    def _stream_fields(
        record: BaseModel | dict[str, Any],
        payload: str,
    ) -> dict[str, str]:
        """Публикую legacy- и raw-контракты одной атомарной записью stream.

        ``payload`` сохраняет обратную совместимость. ``observation`` —
        принадлежащий orchestration антикоррупционный конверт для отдельного
        downstream-проектора. Я намеренно не называю его ``data``: обход
        проектора заставил бы ontology consumer принять конверт за строгий
        ``RawDocument`` и потерять tenant/security context.
        """

        fields = {"payload": payload}
        if isinstance(record, ScrapedRecord):
            fields["observation"] = record.to_raw_observation().model_dump_json()
        return fields
