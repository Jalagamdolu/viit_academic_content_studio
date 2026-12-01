"""Admin: Word template versions (upload -> lint -> activate).

Uploads use the same signature validation as every other upload (viit_documents.uploads)
and must be .docx. The lint (viit_documents.lint) lists the placeholders, checks the
required ones for the template type, and renders once with sample data; a version that
fails cannot be activated. One active version per type; old versions are kept because
rendered outputs reference them. Swapping in VIIT's real template needs no code change.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request, status
from psycopg.types.json import Jsonb
from pydantic import BaseModel
from viit_core.db import fetch_all, fetch_one
from viit_core.storage import StorageError
from viit_documents.lint import LintReport, lint_template
from viit_documents.template_types import (
    REQUIRED,
    TEMPLATE_TYPES,
    AdminTemplateType,
    allowed_fields,
)
from viit_documents.uploads import UploadRejectedError, validate_upload

from viit_api.audit import audit
from viit_api.authz import Action, Kind, Resource, authorize
from viit_api.crud import not_found
from viit_api.deps import Ctx
from viit_api.filenames import clean_filename, filename_from_content_disposition
from viit_api.routers.module1 import conflict, unprocessable
from viit_api.routers.syllabus import storage_of

router = APIRouter(prefix="/templates", tags=["templates"])

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


class TemplateVersionOut(BaseModel):
    id: UUID
    template_type: str
    version: str
    active: bool
    built_in: bool
    original_filename: str | None
    sha256: str | None
    lint_passed: bool
    lint_report: LintReport | None
    created_at: datetime
    activated_at: datetime | None
    uploaded_by_name: str | None


class TemplateTypeOut(BaseModel):
    template_type: str
    required: list[str]
    allowed: list[str]
    versions: list[TemplateVersionOut]


def _out(r: dict[str, Any]) -> TemplateVersionOut:
    return TemplateVersionOut(
        id=r["id"],
        template_type=r["name"],
        version=r["version"],
        active=r["active"],
        built_in=r["storage_path"].startswith("repo:"),
        original_filename=r["original_filename"],
        sha256=r["sha256"],
        lint_passed=r["lint_passed"],
        lint_report=LintReport.model_validate(r["lint_report"]) if r["lint_report"] else None,
        created_at=r["created_at"],
        activated_at=r["activated_at"],
        uploaded_by_name=r["uploaded_by_name"],
    )


_SELECT = (
    "select t.*, coalesce(nullif(p.full_name, ''), p.email) as uploaded_by_name "
    "from app.templates t left join app.profiles p on p.id = t.uploaded_by "
)


@router.get("", response_model=list[TemplateTypeOut])
async def list_templates(ctx: Ctx) -> list[TemplateTypeOut]:
    authorize(ctx.user, Action.UPDATE, Resource(Kind.TEMPLATE))  # admin
    rows = await fetch_all(ctx.conn, _SELECT + "order by t.name, t.created_at desc", ())
    return [
        TemplateTypeOut(
            template_type=t,
            required=sorted(REQUIRED[t]),
            allowed=sorted(allowed_fields(t)),
            versions=[_out(r) for r in rows if r["name"] == t],
        )
        for t in TEMPLATE_TYPES
    ]


@router.post(
    "/{template_type}/versions",
    response_model=TemplateVersionOut,
    status_code=status.HTTP_201_CREATED,
)
async def upload_template(
    template_type: AdminTemplateType,
    request: Request,
    ctx: Ctx,
    content_disposition: Annotated[str | None, Header()] = None,
) -> TemplateVersionOut:
    authorize(ctx.user, Action.CREATE, Resource(Kind.TEMPLATE))
    settings = request.app.state.settings
    storage = storage_of(request)
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > settings.upload_max_bytes:
            raise HTTPException(
                status.HTTP_413_CONTENT_TOO_LARGE,
                {"code": "FILE_TOO_LARGE", "message": "The file is larger than 20 MB."},
            )
        chunks.append(chunk)
    data = b"".join(chunks)
    try:
        info = validate_upload(
            data, max_bytes=settings.upload_max_bytes, max_pages=settings.upload_max_pages
        )
    except UploadRejectedError as exc:
        raise HTTPException(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE
            if exc.code in ("UNSUPPORTED_TYPE", "LEGACY_OFFICE_FILE")
            else status.HTTP_422_UNPROCESSABLE_CONTENT,
            {"code": exc.code, "message": exc.message},
        ) from None
    if info.kind != "docx":
        raise HTTPException(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            {"code": "NOT_DOCX", "message": "Templates must be Word (.docx) files."},
        )
    duplicate = await fetch_one(
        ctx.conn,
        "select version from app.templates where name = %s and sha256 = %s",
        (template_type, info.sha256),
    )
    if duplicate:
        raise conflict(
            f"This file is already uploaded as {duplicate['version']}.", "DUPLICATE_TEMPLATE"
        )

    report = lint_template(template_type, data)
    latest = await fetch_one(
        ctx.conn,
        "select coalesce(max(substring(version from 2)::int), 0) as n from app.templates "
        "where name = %s",
        (template_type,),
    )
    version = f"v{(latest['n'] if latest else 0) + 1}"
    path = f"templates/{template_type}/{uuid.uuid4().hex}.docx"
    try:
        await storage.upload(settings.storage_bucket_course_files, path, data, DOCX_MIME)
    except StorageError:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "File storage is unavailable"
        ) from None
    filename = clean_filename(
        filename_from_content_disposition(content_disposition), f"{template_type}.docx"
    )
    row = await fetch_one(
        ctx.conn,
        "insert into app.templates (name, version, storage_path, sha256, original_filename, "
        "lint_report, lint_passed, uploaded_by) values (%s, %s, %s, %s, %s, %s, %s, %s) "
        "returning id",
        (
            template_type,
            version,
            path,
            info.sha256,
            filename,
            Jsonb(report.model_dump(mode="json")),
            report.passed,
            ctx.user.id,
        ),
    )
    assert row is not None  # noqa: S101 - insert ... returning
    await audit(
        ctx,
        "template.upload",
        entity_type="template",
        entity_id=row["id"],
        details={"template_type": template_type, "version": version, "lint_passed": report.passed},
    )
    created = await fetch_one(ctx.conn, _SELECT + "where t.id = %s", (row["id"],))
    assert created is not None  # noqa: S101
    return _out(created)


@router.post("/{template_id}/activate", response_model=TemplateVersionOut)
async def activate_template(template_id: UUID, ctx: Ctx) -> TemplateVersionOut:
    authorize(ctx.user, Action.UPDATE, Resource(Kind.TEMPLATE))
    t = await fetch_one(ctx.conn, _SELECT + "where t.id = %s", (template_id,))
    if t is None:
        raise not_found()
    if not t["lint_passed"]:
        raise unprocessable(
            "This version failed the template check; fix it and upload a new version.",
            "LINT_FAILED",
        )
    if not t["active"]:
        await ctx.conn.execute(
            "update app.templates set active = false, activated_at = null, activated_by = null "
            "where name = %s and active",
            (t["name"],),
        )
        await ctx.conn.execute(
            "update app.templates set active = true, activated_at = now(), activated_by = %s "
            "where id = %s",
            (ctx.user.id, template_id),
        )
        await audit(
            ctx,
            "template.activate",
            entity_type="template",
            entity_id=template_id,
            details={"template_type": t["name"], "version": t["version"]},
        )
    updated = await fetch_one(ctx.conn, _SELECT + "where t.id = %s", (template_id,))
    assert updated is not None  # noqa: S101
    return _out(updated)
