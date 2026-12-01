"""Where LLM calls are recorded (ops.llm_calls) and looked up for reuse and budgets."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, Protocol
from uuid import UUID

from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool


@dataclass(frozen=True)
class LlmCallRecord:
    """One ops.llm_calls row. `response` is never set for sealed calls."""

    workflow_id: UUID | None
    node: str
    item_key: str
    attempt: int
    model: str
    prompt_name: str
    prompt_version: str
    input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    latency_ms: int | None = None
    cost_usd: float = 0.0
    schema_valid: bool = False
    rules_passed: bool | None = None
    error_code: str | None = None
    retry_count: int = 0
    sealed: bool = False
    response: dict[str, Any] | None = None
    requested_model: str | None = None  # the task's primary model (model = who answered)
    thinking_level: str | None = None
    created_at: datetime | None = None  # the client's clock (None: the database's now())


@dataclass(frozen=True)
class ReusableCall:
    id: int
    response: dict[str, Any]


class CallStore(Protocol):
    async def find_reusable(
        self, workflow_id: UUID, node: str, item_key: str, attempt: int
    ) -> ReusableCall | None: ...
    async def tokens_used(self, workflow_id: UUID) -> int: ...
    async def record(self, call: LlmCallRecord) -> int: ...
    async def quota_exhausted_models(self, since: datetime, until: datetime) -> set[str]: ...
    async def claim_probe(self, model: str, now: datetime, every: timedelta) -> bool: ...


class PostgresCallStore:
    """ops.llm_calls via the worker's pool (role worker_app; insert-only table)."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def find_reusable(
        self, workflow_id: UUID, node: str, item_key: str, attempt: int
    ) -> ReusableCall | None:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "select id, response from ops.llm_calls "
                "where workflow_id = %s and node = %s and item_key = %s and attempt = %s "
                "and schema_valid and response is not null and not sealed "
                "order by id desc limit 1",
                (workflow_id, node, item_key, attempt),
            )
            row = await cur.fetchone()
        return ReusableCall(id=row[0], response=row[1]) if row else None

    async def tokens_used(self, workflow_id: UUID) -> int:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "select coalesce(sum(input_tokens + output_tokens + thinking_tokens), 0) "
                "from ops.llm_calls where workflow_id = %s",
                (workflow_id,),
            )
            row = await cur.fetchone()
        return int(row[0]) if row else 0

    async def record(self, call: LlmCallRecord) -> int:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "insert into ops.llm_calls (workflow_id, node, item_key, attempt, model, "
                "prompt_name, prompt_version, input_tokens, output_tokens, thinking_tokens, "
                "latency_ms, cost_usd, schema_valid, rules_passed, error_code, retry_count, "
                "sealed, response, requested_model, thinking_level, created_at) values "
                "(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
                "%s, %s, coalesce(%s, now())) "
                "returning id",
                (
                    call.workflow_id,
                    call.node,
                    call.item_key,
                    call.attempt,
                    call.model,
                    call.prompt_name,
                    call.prompt_version,
                    call.input_tokens,
                    call.output_tokens,
                    call.thinking_tokens,
                    call.latency_ms,
                    call.cost_usd,
                    call.schema_valid,
                    call.rules_passed,
                    call.error_code,
                    call.retry_count,
                    call.sealed,
                    None if call.sealed or call.response is None else Jsonb(call.response),
                    call.requested_model,
                    call.thinking_level,
                    call.created_at,
                ),
            )
            row = await cur.fetchone()
        if row is None:  # pragma: no cover
            raise RuntimeError("insert into ops.llm_calls returned no id")
        return int(row[0])

    async def quota_exhausted_models(self, since: datetime, until: datetime) -> set[str]:
        """Models whose latest daily-quota 429 in [since, until] (any workflow/process) is newer
        than their latest successful call: a successful probe unblocks the model for all."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "select model from ops.llm_calls where created_at >= %s and created_at <= %s "
                "group by model having max(created_at) filter (where error_code = "
                "'LLM_QUOTA_EXHAUSTED') > coalesce(max(created_at) filter (where schema_valid), "
                "'-infinity')",
                (since, until),
            )
            rows = await cur.fetchall()
        return {str(r[0]) for r in rows}

    async def claim_probe(self, model: str, now: datetime, every: timedelta) -> bool:
        """At most one probe per model per `every`, across all workers: an advisory lock
        serialises the check, and the claim is a row in ops.llm_calls (node quota_probe)."""
        async with self._pool.connection() as conn, conn.transaction():
            await conn.execute(
                "select pg_advisory_xact_lock(hashtext('viit_quota_probe:' || %s))", (model,)
            )
            cur = await conn.execute(
                "insert into ops.llm_calls (node, item_key, attempt, model, prompt_name, "
                "prompt_version, error_code, schema_valid, created_at) "
                "select 'quota_probe', '', 1, %s, 'quota_probe', 'v1', 'LLM_QUOTA_PROBE', "
                "false, %s "
                "where not exists (select 1 from ops.llm_calls where model = %s "
                "and created_at > %s and created_at <= %s "
                "and (error_code = 'LLM_QUOTA_EXHAUSTED' or node = 'quota_probe')) returning id",
                (model, now, model, now - every, now),
            )
            row = await cur.fetchone()
        return row is not None


@dataclass
class InMemoryCallStore:
    """Test double with the same semantics (append-only list)."""

    rows: list[LlmCallRecord] = field(default_factory=list)

    async def find_reusable(
        self, workflow_id: UUID, node: str, item_key: str, attempt: int
    ) -> ReusableCall | None:
        for i in range(len(self.rows) - 1, -1, -1):
            r = self.rows[i]
            if (
                (r.workflow_id, r.node, r.item_key, r.attempt)
                == (workflow_id, node, item_key, attempt)
                and r.schema_valid
                and r.response is not None
                and not r.sealed
            ):
                return ReusableCall(id=i + 1, response=r.response)
        return None

    async def tokens_used(self, workflow_id: UUID) -> int:
        return sum(
            r.input_tokens + r.output_tokens + r.thinking_tokens
            for r in self.rows
            if r.workflow_id == workflow_id
        )

    async def record(self, call: LlmCallRecord) -> int:
        self.rows.append(call if not call.sealed else replace(call, response=None))
        return len(self.rows)

    async def quota_exhausted_models(self, since: datetime, until: datetime) -> set[str]:
        last_error: dict[str, datetime] = {}
        last_ok: dict[str, datetime] = {}
        for r in self.rows:
            at = r.created_at or until
            if not since <= at <= until:
                continue
            if r.error_code == "LLM_QUOTA_EXHAUSTED":
                last_error[r.model] = max(at, last_error.get(r.model, at))
            elif r.schema_valid:
                last_ok[r.model] = max(at, last_ok.get(r.model, at))
        return {m for m, t in last_error.items() if m not in last_ok or t > last_ok[m]}

    async def claim_probe(self, model: str, now: datetime, every: timedelta) -> bool:
        # no await between the check and the append: atomic for every task on this loop
        recent = any(
            r.model == model
            and (r.error_code == "LLM_QUOTA_EXHAUSTED" or r.node == "quota_probe")
            and r.created_at is not None
            and now - every < r.created_at <= now
            for r in self.rows
        )
        if recent:
            return False
        self.rows.append(
            LlmCallRecord(
                workflow_id=None, node="quota_probe", item_key="", attempt=1, model=model,
                prompt_name="quota_probe", prompt_version="v1", error_code="LLM_QUOTA_PROBE",
                created_at=now,
            )
        )  # fmt: skip
        return True
