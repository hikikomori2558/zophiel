from __future__ import annotations

import hashlib
import json

from scraper_orchestration.core.contracts import ScrapeTask


def canonical_task_dedupe_key(task: ScrapeTask) -> str:
    identity = {
        "version": 2,
        "tenant_id": task.tenant_id,
        "parser_type": task.parser_type,
    }
    if task.dedupe_key:
        identity["explicit_key"] = task.dedupe_key
    else:
        identity.update(
            {
                "project_id": task.project_id,
                "campaign_id": task.campaign_id,
                "target_url": str(task.target_url).rstrip("/"),
                "headers": task.headers,
                "payload": task.payload,
            }
        )
    token = hashlib.sha256(
        json.dumps(
            identity,
            allow_nan=False,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return f"v2-{token}"
