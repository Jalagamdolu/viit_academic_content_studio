"""Module 4: course resource curation (LangGraph).

    load_context -> gather (Python: queries, free sources side by side, rules filter, guarded
      link check: 8 at once, 2 per host, a host skipped after 2 timeouts)
      -> rank_unit x N (Send; ONE LLM call per unit on the model chain)
      -> select (Python: >=1 text, a video if one is offered, 3-6 per unit) -> save draft list

- URLs only ever come from sources/catalogue (never from the model); every candidate shown
  passed the SSRF-guarded link check.
- Candidate text is untrusted: cleaned, capped and placed inside a marked data block; the
  model returns indexes + scores + CO codes + a short reason (no URL field).
- A unit whose ranking call fails (quota used up on every model, unavailable, ...) is saved
  UNRANKED: its verified candidates are all offered for faculty to pick by hand.
"""

from __future__ import annotations

import asyncio
import operator
import re
import time
from datetime import UTC, datetime
from typing import Annotated, Any, TypedDict, cast
from uuid import UUID

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send
from psycopg.types.json import Jsonb
from viit_core.logging import get_logger
from viit_llm.errors import LlmError
from viit_llm.prompts import RESOURCE_RANK_V1
from viit_rules.resources import ListItem, ResourceRules, check_list, dedupe_key, filter_candidates
from viit_schemas.llm.resource_rank import ResourceRankV1
from viit_schemas.resources import TEXT_TYPES, Candidate, LinkStatus, ResourceType

from viit_worker.deps import WorkerDeps
from viit_worker.jobs import JobFailedError, authorize_requester, fetch_all, fetch_one
from viit_worker.resources.linkcheck import LinkCheckRun
from viit_worker.resources.sources import SourceClient, SourceError, clean_text

log = get_logger("viit_worker.resource_curate")

GRAPH_NAME = "resource_curate"
PER_SOURCE = 4  # results per source per query
MAX_CANDIDATES_PER_UNIT = 20
PROMPT_TITLE_MAX = 160
PROMPT_TEXT_MAX = 280
TARGET_PER_UNIT = 5  # within the 3-6 rule
MIN_SCORE = 0.4
SOURCE_MAX_FAILURES = 2  # per run; then the source is skipped (and reported)


def merge(left: dict[str, Any] | None, right: dict[str, Any] | None) -> dict[str, Any]:
    return {**(left or {}), **(right or {})}


class CurateState(TypedDict, total=False):
    execution_id: str
    offering_id: str
    syllabus_version_id: str
    context: dict[str, Any]
    candidates: dict[str, list[dict[str, Any]]]  # str(unit_index) -> candidates
    rankings: Annotated[dict[str, list[dict[str, Any]]], merge]
    unranked: Annotated[list[int], operator.add]
    llm_call_ids: Annotated[list[int], operator.add]
    warnings: list[str]
    resource_list_id: str
    outcome: str


class RankTask(TypedDict):
    execution_id: str
    unit_index: int
    context: dict[str, Any]
    candidates: list[dict[str, Any]]


_MARKERS = re.compile(r"<{2,}|>{2,}")


def untrusted(value: str, limit: int) -> str:
    """Provider text for the prompt: cleaned, capped, and unable to close the data block."""
    return _MARKERS.sub(" ", clean_text(value, limit)).replace('"', "'")


def candidates_block(candidates: list[dict[str, Any]]) -> str:
    lines = []
    for i, c in enumerate(candidates):
        minutes = f" | {round(c['duration_s'] / 60)} min" if c.get("duration_s") else ""
        lines.append(
            f"[{i}] type={c['type']} | source={c['source']}{minutes} | "
            f'title: "{untrusted(c["title"], PROMPT_TITLE_MAX)}" | '
            f'about: "{untrusted(c.get("description") or "", PROMPT_TEXT_MAX)}"'
        )
    return "\n".join(lines) or "(no candidates)"


def unit_queries(unit: dict[str, Any]) -> list[str]:
    topics = [t["title"] for t in unit["topics"]][:2]
    queries = [unit["title"]]
    queries += [t for t in topics if t.lower() not in unit["title"].lower()]
    return queries[:3]


def select_for_unit(
    candidates: list[dict[str, Any]], ranked: list[dict[str, Any]], rules: ResourceRules
) -> list[int]:
    """Indexes to include: best-scored first, at least one text resource (and a video when one
    is offered, e.g. an NPTEL catalogue row), 3-6 total."""
    order = [
        r["index"] for r in sorted(ranked, key=lambda r: -r["score"]) if r["score"] >= MIN_SCORE
    ]
    chosen: list[int] = []

    def take(pred: Any) -> None:
        for i in order:
            if i not in chosen and pred(candidates[i]):
                chosen.append(i)
                return

    take(lambda c: c["type"] == ResourceType.VIDEO.value)
    take(lambda c: c["type"] in {t.value for t in TEXT_TYPES})
    for i in order:
        if len(chosen) >= min(TARGET_PER_UNIT, rules.max_per_unit):
            break
        if i not in chosen:
            chosen.append(i)
    return chosen


def build_graph(deps: WorkerDeps, checkpointer: Any) -> Any:
    settings = deps.settings
    rules = ResourceRules(
        language=settings.resources_language,
        min_per_unit=settings.resources_min_per_unit,
        max_per_unit=settings.resources_max_per_unit,
        max_video_minutes=settings.resources_max_video_minutes,
    )

    async def load_context(state: CurateState) -> dict[str, Any]:
        async with deps.pool.connection() as conn:
            row = await fetch_one(
                conn,
                "select o.faculty_id, c.department_id, c.code, c.title, "
                "v.status::text as sv_status, w.requested_by from app.course_offerings o "
                "join app.courses c on c.id = o.course_id "
                "join app.syllabus_versions v on v.id = %s and v.offering_id = o.id "
                "join ops.workflow_executions w on w.id = %s where o.id = %s",
                (state["syllabus_version_id"], state["execution_id"], state["offering_id"]),
            )
            if row is None:
                raise JobFailedError("CONTEXT_NOT_FOUND")
            if row["sv_status"] != "locked":
                raise JobFailedError("PREREQUISITES_NOT_MET")
            await authorize_requester(
                conn,
                row["requested_by"],
                department_id=row["department_id"],
                faculty_id=row["faculty_id"],
            )
            units = await fetch_all(
                conn,
                "select id::text, number, title from app.units where syllabus_version_id = %s "
                "order by position, number",
                (state["syllabus_version_id"],),
            )
            topics = await fetch_all(
                conn,
                "select t.id::text, t.unit_id::text, t.title from app.topics t join app.units u "
                "on u.id = t.unit_id where u.syllabus_version_id = %s "
                "order by u.position, t.position",
                (state["syllabus_version_id"],),
            )
            cos = await fetch_all(
                conn,
                "select code, statement from app.course_outcomes where syllabus_version_id = %s "
                "order by position",
                (state["syllabus_version_id"],),
            )
        return {
            "context": {
                "course_title": f"{row['code']} {row['title']}",
                "units": [
                    {**u, "topics": [t for t in topics if t["unit_id"] == u["id"]]} for u in units
                ],
                "course_outcomes": cos,
            },
            "warnings": [],
        }

    async def gather(state: CurateState) -> dict[str, Any]:
        started = time.monotonic()
        warnings: list[str] = []
        units = state["context"]["units"]
        queries = [unit_queries(u) for u in units]
        sources = list(deps.resource_sources or [])

        async def search_source(source: SourceClient) -> dict[tuple[int, int], list[Candidate]]:
            """One source, query after query (its own throttle and failure count)."""
            found: dict[tuple[int, int], list[Candidate]] = {}
            failures = 0
            cap: int | None = getattr(source, "queries_per_unit", None)
            for ui, unit_qs in enumerate(queries):
                # a rate-limited source gets fewer searches per unit: the specific topics
                # first (a bare unit title like "Trees" finds botany and bands), more results each
                limited = (unit_qs[1:] + unit_qs[:1])[:cap] if cap else unit_qs
                limit = -(-PER_SOURCE * len(unit_qs) // len(limited)) if cap else PER_SOURCE
                for qi, query in enumerate(limited):
                    if failures >= SOURCE_MAX_FAILURES:
                        return found
                    try:
                        found[(ui, qi)] = await source.search(query, limit)
                    except SourceError as exc:  # one slow answer does not drop a source
                        failures += 1
                        log.warning(
                            "resources.source_failed", source=source.source.value, reason=str(exc)
                        )
                        if failures == SOURCE_MAX_FAILURES:
                            warnings.append(
                                f"{source.source.value}: skipped after {SOURCE_MAX_FAILURES} "
                                f"failures (last: {str(exc)[:60]})"
                            )
            return found

        # sources run side by side; results are put back in query-then-source order
        per_source = await asyncio.gather(*(search_source(s) for s in sources))
        kept_by_unit: list[list[Candidate]] = []
        for ui, unit_qs in enumerate(queries):
            found: list[Candidate] = []
            for qi in range(len(unit_qs)):
                for result in per_source:
                    found += result.get((ui, qi), [])
            kept, _ = filter_candidates(found, rules)
            kept_by_unit.append(kept[: MAX_CANDIDATES_PER_UNIT * 2])

        # links: one run for the whole search (parallel, per-host limits, slow hosts skipped);
        # first the top MAX_CANDIDATES_PER_UNIT of every unit, then more only where short
        verified: list[list[Candidate]] = [[] for _ in units]
        if deps.link_checker is not None:
            run = LinkCheckRun(deps.link_checker)
            cursor = [0] * len(units)
            while True:
                batch: list[tuple[int, Candidate]] = []
                for ui, kept in enumerate(kept_by_unit):
                    need = MAX_CANDIDATES_PER_UNIT - len(verified[ui])
                    take = kept[cursor[ui] : cursor[ui] + need] if need > 0 else []
                    cursor[ui] += len(take)
                    batch += [(ui, c) for c in take]
                if not batch:
                    break
                results = await run.check_many([c.url for _, c in batch])
                for (ui, c), res in zip(batch, results, strict=True):
                    if res.status == LinkStatus.OK:
                        verified[ui].append(c)
        out = {str(ui): [c.model_dump(mode="json") for c in v] for ui, v in enumerate(verified)}
        log.info(
            "resources.gathered",
            execution_id=state["execution_id"],
            units=len(out),
            candidates=sum(len(v) for v in out.values()),
            warnings=len(warnings),
            seconds=round(time.monotonic() - started, 1),
        )
        return {"candidates": out, "warnings": warnings}

    def fan_out(state: CurateState) -> list[Send]:
        return [
            Send(
                "rank_unit",
                RankTask(
                    execution_id=state["execution_id"],
                    unit_index=int(ui),
                    context=state["context"],
                    candidates=cands,
                ),
            )
            for ui, cands in state["candidates"].items()
            if cands
        ] or [Send("select", state)]

    async def rank_unit(task: RankTask) -> dict[str, Any]:
        ctx = task["context"]
        unit = ctx["units"][task["unit_index"]]
        llm_task = settings.llm_task("resources")
        try:
            result = await deps.llm.generate(
                RESOURCE_RANK_V1,
                {
                    "course_title": ctx["course_title"],
                    "unit": f"Unit {unit['number']}: {unit['title']}",
                    "topics": "\n".join(f"- {t['title']}" for t in unit["topics"]) or "(none)",
                    "course_outcomes": "\n".join(
                        f"{c['code']}: {c['statement']}" for c in ctx["course_outcomes"]
                    ),
                    "candidates": candidates_block(task["candidates"]),
                },
                ResourceRankV1,
                model=llm_task.model,
                chain=llm_task.chain,
                thinking_level=llm_task.thinking_level,
                workflow_id=UUID(task["execution_id"]),
                node="rank_unit",
                item_key=f"unit-{task['unit_index']}",
            )
        except LlmError as exc:  # never raise in a parallel branch; offer this unit unranked
            log.warning("resources.unranked", unit=task["unit_index"], error_code=exc.code)
            return {"unranked": [task["unit_index"]]}
        valid_cos = {c["code"] for c in ctx["course_outcomes"]}
        n = len(task["candidates"])
        seen: set[int] = set()
        ranked = []
        for r in result.value.ranked:
            if 0 <= r.index < n and r.index not in seen:  # ignore made-up indexes
                seen.add(r.index)
                ranked.append(
                    {
                        "index": r.index,
                        "score": round(r.score, 3),
                        "co_codes": [c for c in r.co_codes if c in valid_cos],
                        "reason": clean_text(r.reason, 200),
                    }
                )
        return {"rankings": {str(task["unit_index"]): ranked}, "llm_call_ids": [result.call_id]}

    async def select(state: CurateState) -> dict[str, Any]:
        ctx = state["context"]
        now = datetime.now(UTC)
        rows: list[dict[str, Any]] = []
        items: list[ListItem] = []
        seen_urls: set[str] = set()
        for ui_str, cands in (state.get("candidates") or {}).items():
            ui = int(ui_str)
            unit = ctx["units"][ui]
            ranked = (state.get("rankings") or {}).get(ui_str, [])
            by_index = {r["index"]: r for r in ranked}
            chosen = select_for_unit(cands, ranked, rules)
            order = chosen + [
                r["index"]
                for r in sorted(ranked, key=lambda r: -r["score"])
                if r["index"] not in chosen
            ]
            order += [i for i in range(len(cands)) if i not in order]
            for pos, i in enumerate(order):
                c = cands[i]
                key = dedupe_key(c["url"])
                if key in seen_urls:
                    continue
                seen_urls.add(key)
                r = by_index.get(i)
                include = i in chosen
                rows.append(
                    {
                        "unit_id": unit["id"],
                        "position": ui * 1000 + pos,
                        "candidate": c,
                        "score": r["score"] if r else None,
                        "reason": r["reason"] if r else None,
                        "co_codes": r["co_codes"] if r else [],
                        "removed": not include,
                    }
                )
                if include:
                    items.append(
                        ListItem(
                            unit_index=ui,
                            type=ResourceType(c["type"]),
                            url=c["url"],
                            link_status=LinkStatus.OK,
                            language=c.get("language"),
                            duration_s=c.get("duration_s"),
                        )
                    )
        report = check_list(items, len(ctx["units"]), rules)
        report_json = report.model_dump(mode="json")
        report_json["unranked_units"] = sorted(set(state.get("unranked") or []))
        report_json["source_warnings"] = state.get("warnings") or []
        async with deps.pool.connection() as conn, conn.transaction():
            existing = await fetch_one(
                conn,
                "select id from app.resource_lists where workflow_execution_id = %s",
                (state["execution_id"],),
            )
            if existing is not None:
                return {"resource_list_id": str(existing["id"]), "outcome": "done"}
            requested = await fetch_one(
                conn,
                "select requested_by from ops.workflow_executions where id = %s",
                (state["execution_id"],),
            )
            created = await fetch_one(
                conn,
                "insert into app.resource_lists (offering_id, syllabus_version_id, version, "
                "validation_report, workflow_execution_id, created_by) "
                "select %s, %s, coalesce(max(version), 0) + 1, %s, %s, %s from app.resource_lists "
                "where offering_id = %s returning id",
                (
                    state["offering_id"],
                    state["syllabus_version_id"],
                    Jsonb(report_json),
                    state["execution_id"],
                    requested["requested_by"] if requested else None,
                    state["offering_id"],
                ),
            )
            if created is None:  # pragma: no cover
                raise JobFailedError("SAVE_FAILED")
            for r in rows:
                c = r["candidate"]
                await conn.execute(
                    "insert into app.resource_items (resource_list_id, unit_id, co_codes, "
                    "position, "
                    "source, external_id, url, type, language, source_title, source_description, "
                    "source_author, source_published, duration_s, licence, metadata_refreshed_at, "
                    "link_status, checked_at, ai_score, ai_reason, added_by, removed) values "
                    "(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'ok', "
                    "%s, %s, %s, "
                    "'source', %s)",
                    (
                        created["id"],
                        r["unit_id"],
                        r["co_codes"],
                        r["position"],
                        c["source"],
                        c["external_id"],
                        c["url"],
                        c["type"],
                        c.get("language"),
                        c["title"],
                        c.get("description") or None,
                        c.get("author") or None,
                        c.get("published"),
                        c.get("duration_s"),
                        c.get("licence"),
                        None,
                        now,
                        r["score"],
                        r["reason"],
                        r["removed"],
                    ),
                )
        log.info(
            "resources.saved",
            execution_id=state["execution_id"],
            items=len(rows),
            selected=len(items),
            unranked_units=len(report_json["unranked_units"]),
        )
        return {"resource_list_id": str(created["id"]), "outcome": "done"}

    g = StateGraph(CurateState)
    g.add_node("load_context", load_context)
    g.add_node("gather", gather)
    g.add_node("rank_unit", cast(Any, rank_unit))
    g.add_node("select", select)
    g.add_edge(START, "load_context")
    g.add_edge("load_context", "gather")
    g.add_conditional_edges("gather", fan_out, ["rank_unit", "select"])
    g.add_edge("rank_unit", "select")
    g.add_edge("select", END)
    return g.compile(checkpointer=checkpointer)


async def run_resource_curate(
    deps: WorkerDeps,
    checkpointer: Any,
    *,
    execution_id: UUID,
    offering_id: UUID,
    syllabus_version_id: UUID,
) -> dict[str, Any]:
    graph = build_graph(deps, checkpointer)
    config = {"configurable": {"thread_id": str(execution_id)}, "recursion_limit": 40}
    snapshot = await graph.aget_state(config)
    if snapshot.next:
        values: dict[str, Any] = await graph.ainvoke(None, config)
    elif snapshot.values.get("outcome"):
        values = dict(snapshot.values)
    else:
        values = await graph.ainvoke(
            CurateState(
                execution_id=str(execution_id),
                offering_id=str(offering_id),
                syllabus_version_id=str(syllabus_version_id),
            ),
            config,
        )
    return values
