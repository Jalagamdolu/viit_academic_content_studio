"""Fill a versioned Word template with validated data (docxtpl). No AI, no maths here."""

from __future__ import annotations

import io
from typing import Any

from docxtpl import DocxTemplate
from jinja2 import Environment, StrictUndefined
from pydantic import BaseModel


class RenderError(RuntimeError):
    """The template could not be filled (broken placeholder, unknown field)."""


def _environment() -> Environment:
    # StrictUndefined: a placeholder the data does not have fails loudly instead of rendering
    # as an empty string in an official document. autoescape keeps the XML well-formed.
    return Environment(undefined=StrictUndefined, autoescape=True)


def render_docx(template: bytes, data: BaseModel | dict[str, Any]) -> bytes:
    """Return the filled .docx. `data` is a template-type schema (viit_documents.template_types)."""
    context = data.model_dump(mode="json") if isinstance(data, BaseModel) else data
    try:
        doc = DocxTemplate(io.BytesIO(template))
        doc.render(context, jinja_env=_environment())
        out = io.BytesIO()
        doc.save(out)
    except Exception as exc:  # docxtpl/jinja/lxml raise many types; one stable error out
        raise RenderError(f"{type(exc).__name__}: {exc}") from exc
    return out.getvalue()


def placeholders(template: bytes) -> set[str]:
    """Top-level placeholder names a template uses (raises RenderError if it does not parse)."""
    try:
        doc = DocxTemplate(io.BytesIO(template))
        return set(doc.get_undeclared_template_variables(jinja_env=_environment()))
    except Exception as exc:
        raise RenderError(f"{type(exc).__name__}: {exc}") from exc
