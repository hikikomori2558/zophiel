"""Подпись и привязка operator approval.

Я вынес эту логику в отдельный модуль, чтобы ни API, ни worker не
изобретали свою версию canonical JSON и проверки lease.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

from scraper_orchestration.core.contracts import ApprovalLease, ScrapeTask


_MUTABLE_LEASE_FIELDS = frozenset(
    {
        "state",
        "bound_stream_message_id",
        "consumed_at",
        "revoked_at",
        "revoked_by",
        "revoke_reason",
        "signature",
    }
)


def _canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def approval_task_digest(task: ScrapeTask) -> str:
    """Привязываю approval к смыслу задачи, а не к счётчику retry.

    ``attempt`` меняется при resume, а ``approval`` добавляется уже после
    решения. Всё остальное — target, payload, account/proxy session, deadline
    и tenant context — остаётся под хешем.
    """

    payload = task.model_dump(
        mode="json",
        exclude={"attempt", "approval"},
    )
    return hashlib.sha256(_canonical_json_bytes(payload)).hexdigest()


class ApprovalSigner:
    """HMAC-подпись lease для текущего одного control plane.

    В production эту реализацию можно заменить на асимметричную подпись
    через KMS, не меняя wire contract. Сейчас HMAC лучше неподписанного
    ``authorized_session_confirmed=true`` и не требует тащить новую crypto-
    зависимость.
    """

    def __init__(self, key: str | bytes) -> None:
        key_bytes = key.encode("utf-8") if isinstance(key, str) else key
        if len(key_bytes) < 32:
            raise ValueError("APPROVAL_SIGNING_KEY must contain at least 32 bytes")
        self._key = key_bytes

    @staticmethod
    def signing_payload(lease: ApprovalLease) -> dict[str, Any]:
        return lease.model_dump(
            mode="json",
            exclude=_MUTABLE_LEASE_FIELDS,
        )

    def signature_for(self, lease: ApprovalLease) -> str:
        return hmac.new(
            self._key,
            _canonical_json_bytes(self.signing_payload(lease)),
            hashlib.sha256,
        ).hexdigest()

    def sign(self, lease: ApprovalLease) -> ApprovalLease:
        return lease.model_copy(update={"signature": self.signature_for(lease)})

    def verify(self, lease: ApprovalLease) -> bool:
        expected = self.signature_for(lease)
        return hmac.compare_digest(expected, lease.signature)
