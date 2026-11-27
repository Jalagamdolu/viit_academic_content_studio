"""Audit trail: one ops.audit_log row per create/update/delete/approve, in the same transaction.

`details` holds ids and field names only, never document text (rule 5).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb
from viit_core.logging import current_correlation_id

from viit_api.deps import RequestContext


async def audit(
    ctx: RequestContext,
    action: str,
    *,
    entity_type: str,
    entity_id: UUID | str,
    department_id: UUID | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    await ctx.conn.execute(
        "insert into ops.audit_log "
        "(actor_id, actor_kind, action, entity_type, entity_id, department_id, "
        "correlation_id, details) "
        "values (%s, 'user', %s, %s, %s, %s, %s, %s)",
        (
            ctx.user.id,
            action,
            entity_type,
            str(entity_id),
            department_id,
            current_correlation_id(),
            Jsonb(details or {}),
        ),
    )
