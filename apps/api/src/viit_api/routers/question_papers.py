"""Module 2: question papers (sealed lane; never Drive, email or logs).

Owner faculty + their HoD only (Kind.EXAM: never IQAC, never admin). Paper text is read
from and written to the exam schema only, under RLS; the request log carries paths and
status codes, never bodies. Downloads: the approved master PDF from the sealed bucket,
stamped on every page with who/when/log id, recorded in exam.download_log, no-store.
Non-synthetic (real) papers are refused unless GEMINI_KEY_TIER=paid (rule 7).
"""

from __future__ import annotations

import io
import uuid
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response, status
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field
from pypdf import PageObject, PdfReader, PdfWriter
from viit_core.db import fetch_all, fetch_one
from viit_core.storage import StorageError
from viit_rules.blueprint import BlueprintSpec, PaperQuestion, check_paper
from viit_schemas.syllabus import ValidationReport

from viit_api.audit import audit
from viit_api.authz import Action, Kind, Resource, authorize, can_list, is_allowed
from viit_api.crud import not_found
from viit_api.deps import Ctx
from viit_api.routers.module1 import ReviewIn, _enqueue, conflict, unprocessable, use_job_queue
from viit_api.routers.syllabus import storage_of

router = APIRouter(tags=["question_papers"])
IST_LABEL = "UTC"


class BlueprintOut(BaseModel):
    id: UUID
    name: str
    total_marks: int
    duration_minutes: int
    parts: list[dict[str, Any]]
    synthetic: bool


class PaperSummary(BaseModel):
    id: UUID
    version: int
    status: str
    synthetic: bool
    blueprint: str
    created_at: datetime


class PapersView(BaseModel):
    offering_id: UUID
    papers: list[PaperSummary]
    can_generate: bool


class QuestionOut(BaseModel):
    id: UUID
    part: str
    slot: int
    text: str
    marks: int
    unit_number: int | None
    co_code: str | None
    bloom_level: str | None
    tagged_bloom: str | None
    tagged_co: str | None


class PaperOut(BaseModel):
    id: UUID
    offering_id: UUID
    syllabus_version_id: UUID
    version: int
    status: str
    synthetic: bool
    blueprint: BlueprintOut
    questions: list[QuestionOut]
    report: ValidationReport
    has_master: bool
    downloads: int
    can_edit: bool
    can_submit: bool
    can_review: bool
    can_release: bool
    can_download: bool


async def _offering(ctx: Ctx, offering_id: UUID) -> dict[str, Any]:
    row = await fetch_one(
        ctx.conn,
        "select o.id, o.faculty_id, c.department_id from app.course_offerings o "
        "join app.courses c on c.id = o.course_id where o.id = %s",
        (offering_id,),
    )
    if row is None:
        raise not_found()
    return row


def _exam(row: dict[str, Any], state: str | None = None) -> Resource:
    return Resource(
        Kind.EXAM,
        id=row.get("id"),
        department_id=row["department_id"],
        owner_id=row["faculty_id"],
        created_by=row.get("created_by"),
        submitted_by=row.get("submitted_by"),
        edited_by=frozenset(row.get("edited_by") or []),
        state=state,
    )


async def _paper(ctx: Ctx, paper_id: UUID) -> dict[str, Any]:
    row = await fetch_one(
        ctx.conn,
        "select q.*, q.status::text as status_text, o.faculty_id, c.department_id "
        "from exam.question_papers q join app.course_offerings o on o.id = q.offering_id "
        "join app.courses c on c.id = o.course_id where q.id = %s",
        (paper_id,),
    )
    if row is None:  # RLS hides papers from everyone but the owner and their HoD
        raise not_found()
    last = await fetch_one(
        ctx.conn,
        "select actor_id from app.approvals where entity_type = 'question_paper' "
        "and entity_id = %s and to_state = 'submitted' order by created_at desc limit 1",
        (paper_id,),
    )
    row["submitted_by"] = last["actor_id"] if last else None
    return row


def _blueprint(row: dict[str, Any]) -> BlueprintOut:
    spec = BlueprintSpec.model_validate(row["spec"])
    return BlueprintOut(
        id=row["id"],
        name=row["name"],
        total_marks=spec.total_marks,
        duration_minutes=spec.duration_minutes,
        parts=[p.model_dump() for p in spec.parts],
        synthetic=row["synthetic"],
    )


async def _report(
    ctx: Ctx, p: dict[str, Any]
) -> tuple[ValidationReport, list[QuestionOut], BlueprintOut]:
    bp = await fetch_one(
        ctx.conn,
        "select id, name, spec, synthetic from exam.blueprints where id = %s",
        (p["blueprint_id"],),
    )
    if bp is None:  # pragma: no cover
        raise not_found()
    rows = await fetch_all(
        ctx.conn,
        "select id, part, slot, text, marks, unit_number, co_code, bloom_level, tagged_bloom, "
        "tagged_co from exam.paper_questions where paper_id = %s order by position",
        (p["id"],),
    )
    cos = await fetch_all(
        ctx.conn,
        "select code from app.course_outcomes where syllabus_version_id = %s",
        (p["syllabus_version_id"],),
    )
    units = await fetch_all(
        ctx.conn,
        "select number from app.units where syllabus_version_id = %s",
        (p["syllabus_version_id"],),
    )
    report = check_paper(
        [PaperQuestion(**{k: r[k] for k in r if k != "id"}) for r in rows],
        BlueprintSpec.model_validate(bp["spec"]),
        [c["code"] for c in cos],
        [u["number"] for u in units],
        trust_tags=False,  # the slot plan (and the faculty's edits) decide; tags warn
    )
    return report, [QuestionOut.model_validate(r) for r in rows], _blueprint(bp)


async def _out(ctx: Ctx, p: dict[str, Any]) -> PaperOut:
    report, questions, blueprint = await _report(ctx, p)
    master = await fetch_one(
        ctx.conn,
        "select id from exam.paper_outputs where paper_id = %s and version = %s",
        (p["id"], p["version"]),
    )
    downloads = await fetch_one(
        ctx.conn, "select count(*)::int as n from exam.download_log where paper_id = %s", (p["id"],)
    )
    resource = _exam(p, p["status_text"])
    editable = p["status_text"] in ("draft", "changes_requested")
    return PaperOut(
        id=p["id"],
        offering_id=p["offering_id"],
        syllabus_version_id=p["syllabus_version_id"],
        version=p["version"],
        status=p["status_text"],
        synthetic=p["synthetic"],
        blueprint=blueprint,
        questions=questions,
        report=report,
        has_master=master is not None,
        downloads=downloads["n"] if downloads else 0,
        can_edit=editable and is_allowed(ctx.user, Action.UPDATE, resource),
        can_submit=editable and report.passed and is_allowed(ctx.user, Action.SUBMIT, resource),
        can_review=p["status_text"] == "submitted"
        and is_allowed(ctx.user, Action.APPROVE, resource),
        can_release=p["status_text"] == "approved"
        and is_allowed(ctx.user, Action.RELEASE, resource),
        can_download=master is not None and is_allowed(ctx.user, Action.READ, resource),
    )


@router.get("/question-papers/blueprints", response_model=list[BlueprintOut])
async def list_blueprints(ctx: Ctx) -> list[BlueprintOut]:
    if not can_list(ctx.user, Kind.EXAM):
        authorize(ctx.user, Action.READ, Resource(Kind.EXAM))  # raises 403
    rows = await fetch_all(
        ctx.conn, "select id, name, spec, synthetic from exam.blueprints order by name"
    )
    return [_blueprint(r) for r in rows]


@router.get("/offerings/{offering_id}/question-papers", response_model=PapersView)
async def list_papers(offering_id: UUID, ctx: Ctx) -> PapersView:
    o = await _offering(ctx, offering_id)
    authorize(ctx.user, Action.READ, _exam(o))
    rows = await fetch_all(
        ctx.conn,
        "select q.id, q.version, q.status::text as status, q.synthetic, b.name as blueprint, "
        "q.created_at from exam.question_papers q join exam.blueprints b on b.id = q.blueprint_id "
        "where q.offering_id = %s order by q.version desc",
        (offering_id,),
    )
    return PapersView(
        offering_id=offering_id,
        papers=[PaperSummary.model_validate(r) for r in rows],
        can_generate=is_allowed(ctx.user, Action.CREATE, _exam(o)),
    )


class GenerateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    syllabus_version_id: UUID
    blueprint_id: UUID
    synthetic: bool = True


@router.post(
    "/offerings/{offering_id}/question-papers/generate", status_code=status.HTTP_202_ACCEPTED
)
async def generate_paper(
    offering_id: UUID, body: GenerateIn, request: Request, ctx: Ctx
) -> dict[str, Any]:
    o = await _offering(ctx, offering_id)
    authorize(ctx.user, Action.CREATE, _exam(o))
    if not body.synthetic and request.app.state.settings.gemini_key_tier != "paid":
        raise unprocessable(
            "Real question papers need a paid Gemini key (rule 7). Use synthetic data for now.",
            "PAID_KEY_REQUIRED",
        )
    sv = await fetch_one(
        ctx.conn,
        "select status::text as status from app.syllabus_versions "
        "where id = %s and offering_id = %s",
        (body.syllabus_version_id, offering_id),
    )
    if sv is None:
        raise not_found("Syllabus not found")
    if sv["status"] != "locked":
        raise conflict("Lock the syllabus first.", "SYLLABUS_NOT_LOCKED")
    bp = await fetch_one(
        ctx.conn, "select synthetic from exam.blueprints where id = %s", (body.blueprint_id,)
    )
    if bp is None:
        raise not_found("Blueprint not found")
    job = await _enqueue(
        ctx,
        request,
        task="viit:paper_generate",
        offering_id=offering_id,
        args={
            "offering_id": str(offering_id),
            "syllabus_version_id": str(body.syllabus_version_id),
            "blueprint_id": str(body.blueprint_id),
            "synthetic": "true" if body.synthetic else "false",
        },
        lock=f"paper:{offering_id}",
        key=f"paper:{offering_id}:{uuid.uuid4()}",
    )
    await audit(
        ctx,
        "question_paper.generate",
        entity_type="offering",
        entity_id=offering_id,
        department_id=o["department_id"],
        details={"synthetic": body.synthetic},
    )
    return {"job_id": job["execution_id"]}


@router.get("/question-papers/{paper_id}", response_model=PaperOut)
async def get_paper(paper_id: UUID, ctx: Ctx) -> PaperOut:
    p = await _paper(ctx, paper_id)
    authorize(ctx.user, Action.READ, _exam(p, p["status_text"]))
    return await _out(ctx, p)


class QuestionEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    text: str | None = Field(default=None, min_length=1, max_length=2000)
    unit_number: int | None = None
    co_code: str | None = Field(default=None, max_length=20)
    bloom_level: str | None = Field(default=None, pattern=r"^L[1-6]$")


class QuestionsEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    questions: list[QuestionEdit] = Field(max_length=100)


async def _store_report(ctx: Ctx, p: dict[str, Any]) -> ValidationReport:
    report, _, _ = await _report(ctx, p)
    await ctx.conn.execute(
        "update exam.question_papers set validation_report = %s where id = %s",
        (Jsonb(report.model_dump(mode="json")), p["id"]),
    )
    return report


@router.put("/question-papers/{paper_id}/questions", response_model=PaperOut)
async def edit_questions(paper_id: UUID, body: QuestionsEdit, ctx: Ctx) -> PaperOut:
    p = await _paper(ctx, paper_id)
    authorize(ctx.user, Action.UPDATE, _exam(p, p["status_text"]))
    if p["status_text"] not in ("draft", "changes_requested"):
        raise conflict("This version is locked.", "LOCKED")
    for e in body.questions:
        fields = e.model_dump(exclude_unset=True, exclude={"id"})
        if not fields:
            continue
        cols = ", ".join(f"{k} = %s" for k in fields)  # keys from the fixed QuestionEdit model
        result = await ctx.conn.execute(
            f"update exam.paper_questions set {cols} where id = %s and paper_id = %s",  # noqa: S608
            (*fields.values(), e.id, paper_id),
        )
        if result.rowcount != 1:
            raise not_found("Question not found")
    report = await _store_report(ctx, await _paper(ctx, paper_id))
    await audit(
        ctx,
        "question_paper.edit",
        entity_type="question_paper",
        entity_id=paper_id,
        department_id=p["department_id"],
        details={"questions": len(body.questions), "passed": report.passed},
    )
    return await _out(ctx, await _paper(ctx, paper_id))


async def _transition(
    ctx: Ctx, request: Request, paper_id: UUID, action: Action, to_state: str, comment: str | None
) -> PaperOut:
    p = await _paper(ctx, paper_id)
    authorize(ctx.user, action, _exam(p, p["status_text"]))
    if action == Action.SUBMIT:
        if p["status_text"] not in ("draft", "changes_requested"):
            raise conflict("Only a draft can be submitted.", "NOT_SUBMITTABLE")
        report = await _store_report(ctx, p)
        if not report.passed:
            raise unprocessable("Fix the errors before submitting.", "VALIDATION_FAILED")
    elif action == Action.RELEASE:
        if p["status_text"] != "approved":
            raise conflict("Only an approved paper can be released.", "NOT_APPROVED")
    elif p["status_text"] != "submitted":
        raise conflict("Only a submitted paper can be reviewed.", "NOT_SUBMITTED")
    await use_job_queue(ctx, request)
    await ctx.conn.execute(
        "insert into app.approvals (offering_id, entity_type, entity_id, entity_version, "
        "from_state, to_state, actor_id, comment) "
        "values (%s, 'question_paper', %s, %s, %s, %s, %s, %s)",
        (
            p["offering_id"],
            paper_id,
            p["version"],
            p["status_text"],
            to_state,
            ctx.user.id,
            comment,
        ),
    )
    await audit(
        ctx,
        f"question_paper.{action.value}",
        entity_type="question_paper",
        entity_id=paper_id,
        department_id=p["department_id"],
        details={"from": p["status_text"], "to": to_state, "has_comment": bool(comment)},
    )
    return await _out(ctx, await _paper(ctx, paper_id))


@router.post("/question-papers/{paper_id}/submit", response_model=PaperOut)
async def submit(
    paper_id: UUID, request: Request, ctx: Ctx, body: ReviewIn | None = None
) -> PaperOut:
    return await _transition(
        ctx, request, paper_id, Action.SUBMIT, "submitted", (body or ReviewIn()).comment
    )


@router.post("/question-papers/{paper_id}/approve", response_model=PaperOut)
async def approve(
    paper_id: UUID, request: Request, ctx: Ctx, body: ReviewIn | None = None
) -> PaperOut:
    return await _transition(
        ctx, request, paper_id, Action.APPROVE, "approved", (body or ReviewIn()).comment
    )


@router.post("/question-papers/{paper_id}/request-changes", response_model=PaperOut)
async def request_changes(paper_id: UUID, body: ReviewIn, request: Request, ctx: Ctx) -> PaperOut:
    if not (body.comment or "").strip():
        raise unprocessable("Say what should change.", "COMMENT_REQUIRED")
    return await _transition(
        ctx, request, paper_id, Action.REQUEST_CHANGES, "changes_requested", body.comment
    )


@router.post("/question-papers/{paper_id}/release", response_model=PaperOut)
async def release(
    paper_id: UUID, request: Request, ctx: Ctx, body: ReviewIn | None = None
) -> PaperOut:
    return await _transition(
        ctx, request, paper_id, Action.RELEASE, "released", (body or ReviewIn()).comment
    )


def _stamp_page(width: float, height: float, text: str) -> PageObject:
    """A transparent page that draws `text` (dark red, Helvetica 8pt) in the header and
    footer bands and once diagonally across the middle; merged INTO each page's content,
    so every viewer and printer shows it (annotations can be hidden or stripped)."""
    safe = text.encode("latin-1", "replace").decode("latin-1")
    safe = safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    ops = [
        "q 0.63 0 0 rg BT /F1 8 Tf",
        f"1 0 0 1 24 12 Tm ({safe}) Tj",
        f"1 0 0 1 24 {height - 20:.0f} Tm ({safe}) Tj",
        "ET Q",
        "q 0.63 0 0 rg /GS1 gs BT /F1 14 Tf",
        f"0.7071 0.7071 -0.7071 0.7071 {width * 0.12:.0f} {height * 0.2:.0f} Tm ({safe}) Tj",
        "ET Q",
    ]
    stream = "\n".join(ops).encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d] "
        b"/Resources << /Font << /F1 4 0 R >> /ExtGState << /GS1 << /ca 0.25 >> >> >> "
        b"/Contents 5 0 R >>" % (round(width), round(height)),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for n, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % n + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 6\n0000000000 65535 f \n"
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % xref
    return PdfReader(io.BytesIO(bytes(out))).pages[0]


def watermark_pdf(pdf: bytes, text: str) -> bytes:
    """Draw `text` into every page's content (header, footer, faint diagonal) and record it
    in the document metadata."""
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf)))
    for page in writer.pages:
        box = page.mediabox
        page.merge_page(_stamp_page(float(box.width), float(box.height), text))
    writer.add_metadata({"/Subject": text})
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


@router.get("/question-papers/{paper_id}/download")
async def download_paper(paper_id: UUID, request: Request, ctx: Ctx) -> Response:
    p = await _paper(ctx, paper_id)
    authorize(ctx.user, Action.READ, _exam(p, p["status_text"]))
    if p["status_text"] not in ("approved", "released"):
        raise conflict("Only an approved paper can be downloaded.", "NOT_APPROVED")
    master = await fetch_one(
        ctx.conn,
        "select id, pdf_path from exam.paper_outputs where paper_id = %s and version = %s",
        (paper_id, p["version"]),
    )
    if master is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "The paper is still being prepared.")
    try:
        pdf = await storage_of(request).download(
            request.app.state.settings.storage_bucket_sealed_papers, master["pdf_path"]
        )
    except StorageError:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "File storage is unavailable"
        ) from None
    log_row = await fetch_one(
        ctx.conn,
        "insert into exam.download_log (paper_id, output_id, user_id, format) "
        "values (%s, %s, %s, 'pdf') returning id, downloaded_at",
        (paper_id, master["id"], ctx.user.id),
    )
    assert log_row is not None  # noqa: S101 - insert ... returning
    stamp = (
        f"CONFIDENTIAL - downloaded by {ctx.user.email} at "
        f"{log_row['downloaded_at'].astimezone(UTC):%Y-%m-%d %H:%M} UTC - download #{log_row['id']}"
    )
    body = watermark_pdf(pdf, stamp)
    await audit(
        ctx,
        "question_paper.download",
        entity_type="question_paper",
        entity_id=paper_id,
        department_id=p["department_id"],
        details={"download_id": log_row["id"]},
    )
    return Response(
        content=body,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="question-paper-v{p["version"]}.pdf"',
            "Cache-Control": "no-store",
        },
    )
