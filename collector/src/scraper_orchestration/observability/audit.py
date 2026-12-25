from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field

UTC = timezone.utc


class AuditEvent(BaseModel):
    event_id: str = Field(default_factory=lambda: str(uuid4()))
    action: str
    actor: str = "system"
    tenant_id: str = "default"
    resource_type: str
    resource_id: str | None = None
    outcome: str
    reason: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    emitted_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
