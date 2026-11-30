"""Template lint: run when an admin uploads a template version; activation needs `passed`.

Checks, in order:
1. the placeholders parse (broken tags such as `{{ course.code` or an unclosed `{% for %}`);
2. no unknown placeholders (a name the template type's schema does not provide);
3. every required placeholder of the type is used;
4. the template renders once with synthetic sample data.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from viit_documents.render import RenderError, placeholders, render_docx
from viit_documents.template_types import REQUIRED, TemplateType, allowed_fields, sample_data

LINT_VERSION = "template-lint-v1"


class LintIssue(BaseModel):
    code: Literal["BROKEN_PLACEHOLDER", "UNKNOWN_PLACEHOLDER", "MISSING_REQUIRED", "RENDER_FAILED"]
    message: str
    field: str | None = None


class LintReport(BaseModel):
    lint_version: str = LINT_VERSION
    template_type: str
    passed: bool
    placeholders: list[str]
    required: list[str]
    issues: list[LintIssue]


def _short(error: Exception) -> str:
    # The error names the tag; never echo document text beyond the first line.
    return str(error).splitlines()[0][:300]


def lint_template(template_type: TemplateType, template: bytes) -> LintReport:
    required = sorted(REQUIRED[template_type])
    issues: list[LintIssue] = []
    try:
        used = placeholders(template)
    except RenderError as exc:
        issues.append(LintIssue(code="BROKEN_PLACEHOLDER", message=_short(exc)))
        return LintReport(
            template_type=template_type,
            passed=False,
            placeholders=[],
            required=required,
            issues=issues,
        )

    allowed = allowed_fields(template_type)
    for name in sorted(used - allowed):
        issues.append(
            LintIssue(
                code="UNKNOWN_PLACEHOLDER",
                field=name,
                message=f"'{name}' is not a {template_type} field "
                f"(allowed: {', '.join(sorted(allowed))}).",
            )
        )
    for name in sorted(REQUIRED[template_type] - used):
        issues.append(
            LintIssue(
                code="MISSING_REQUIRED",
                field=name,
                message=f"The template must use '{name}'.",
            )
        )
    if not issues:
        try:
            render_docx(template, sample_data(template_type))
        except RenderError as exc:
            issues.append(LintIssue(code="RENDER_FAILED", message=_short(exc)))
    return LintReport(
        template_type=template_type,
        passed=not issues,
        placeholders=sorted(used),
        required=required,
        issues=issues,
    )
