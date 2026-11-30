"""CO-PO suggestion: one Gemini call for the whole CO x PO/PSO grid, saved as an AI draft.

No graph: a single call. Python keeps only well-formed cells (known codes, level 0-3, no
duplicates); anything missing is left empty for the faculty member to fill in. Existing
cells (e.g. already edited by faculty) are never overwritten.
"""

from __future__ import annotations

from uuid import UUID

from viit_core.logging import get_logger
from viit_llm.errors import LlmError
from viit_llm.prompts import CO_PO_SUGGESTION_V1
from viit_schemas.llm.co_po_suggestion import CoPoSuggestionV1

from viit_worker.deps import WorkerDeps
from viit_worker.jobs import (
    JobFailedError,
    JobOutcome,
    authorize_requester,
    busy_hook,
    fetch_all,
    fetch_one,
)

log = get_logger("viit_worker.co_po")
NODE = "co_po_suggest"
MAX_JUSTIFICATION = 300


async def run_co_po_suggest(deps: WorkerDeps, matrix_id: UUID, execution_id: UUID) -> JobOutcome:
    async with deps.pool.connection() as conn:
        m = await fetch_one(
            conn,
            "select m.id, m.status::text as status, m.syllabus_version_id, m.offering_id, "
            "o.faculty_id, c.department_id, c.title as course_title, c.program_id, "
            "w.requested_by from app.co_po_matrices m "
            "join app.course_offerings o on o.id = m.offering_id "
            "join app.courses c on c.id = o.course_id "
            "join ops.workflow_executions w on w.id = %s where m.id = %s",
            (execution_id, matrix_id),
        )
        if m is None:
            raise JobFailedError("MATRIX_NOT_FOUND")
        if m["status"] != "draft":
            raise JobFailedError("MATRIX_NOT_DRAFT")
        await authorize_requester(
            conn, m["requested_by"], department_id=m["department_id"], faculty_id=m["faculty_id"]
        )
        cos = await fetch_all(
            conn,
            "select id, code, statement from app.course_outcomes "
            "where syllabus_version_id = %s order by position",
            (m["syllabus_version_id"],),
        )
        outcomes = await fetch_all(
            conn,
            "select id, code, statement, 'po' as kind from app.program_outcomes "
            "where program_id = %s "
            "union all select id, code, statement, 'pso' from app.pso where program_id = %s "
            "order by kind, code",
            (m["program_id"], m["program_id"]),
        )
    if not cos:
        raise JobFailedError("NO_COURSE_OUTCOMES")
    if not outcomes:
        raise JobFailedError("NO_PROGRAM_OUTCOMES")  # TODO(VIIT) #5: PO/PSO lists per programme

    task = deps.settings.llm_task("co_po")
    try:
        result = await deps.llm.generate(
            CO_PO_SUGGESTION_V1,
            {
                "course_title": m["course_title"],
                "course_outcomes": "\n".join(f"{c['code']}: {c['statement']}" for c in cos),
                "outcomes": "\n".join(f"{o['code']}: {o['statement']}" for o in outcomes),
            },
            CoPoSuggestionV1,
            model=task.model,
            fallback_model=task.fallback,
            thinking_level=task.thinking_level,
            workflow_id=execution_id,
            node=NODE,
            item_key=str(matrix_id),
            on_event=busy_hook(deps, execution_id),
        )
    except LlmError as exc:
        raise JobFailedError(exc.code, transient=exc.transient) from None

    co_by_code = {c["code"].strip().upper(): c for c in cos}
    out_by_code = {o["code"].strip().upper(): o for o in outcomes}
    kept: dict[tuple[str, str], tuple[int, str]] = {}
    invalid = 0
    for item in result.value.mappings:
        co = (item.co_code or "").strip().upper()
        out = (item.outcome_code or "").strip().upper()
        if co not in co_by_code or out not in out_by_code or item.level not in (0, 1, 2, 3):
            invalid += 1
            continue
        if (co, out) in kept:
            invalid += 1
            continue
        kept[(co, out)] = (int(item.level), (item.justification or "").strip()[:MAX_JUSTIFICATION])
    expected = len(cos) * len(outcomes)

    async with deps.pool.connection() as conn, conn.transaction():
        for (co, out), (level, why) in kept.items():
            o = out_by_code[out]
            await conn.execute(
                "insert into app.co_po_mappings (course_outcome_id, program_outcome_id, pso_id, "
                "level, justification, set_by) values (%s, %s, %s, %s, %s, 'ai') "
                "on conflict on constraint co_po_mappings_key do nothing",
                (
                    co_by_code[co]["id"],
                    o["id"] if o["kind"] == "po" else None,
                    o["id"] if o["kind"] == "pso" else None,
                    level,
                    why,
                ),
            )
        await conn.execute(
            "update app.co_po_matrices set llm_call_id = %s where id = %s and status = 'draft'",
            (result.call_id, matrix_id),
        )
    missing = expected - len(kept)
    log.info(
        "co_po.suggested",
        matrix_id=str(matrix_id),
        cells=len(kept),
        missing=missing,
        invalid=invalid,
        reused_llm_call=result.reused,
    )
    return JobOutcome(
        status="done" if missing == 0 and invalid == 0 else "needs_attention",
        result={
            "matrix_id": str(matrix_id),
            "cells": len(kept),
            "missing": missing,
            "invalid": invalid,
            "llm_call_id": result.call_id,
        },
    )
