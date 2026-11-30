"""Locate versioned templates.

Built-in templates ship with the code under `packages/documents/templates/<type>/<v>/`
and are referenced from app.templates as `repo:<type>/<v>/template.docx`. Uploaded
versions live in the private course-files bucket (any other storage_path).
"""

from pathlib import Path

# packages/documents/templates (this file is packages/documents/src/viit_documents/templates.py)
TEMPLATES_ROOT = Path(__file__).resolve().parents[2] / "templates"
REPO_PREFIX = "repo:"


def template_path(name: str, version: str = "v1") -> Path:
    """Return the folder `templates/<name>/<version>/`."""
    return TEMPLATES_ROOT / name / version


def is_repo_path(storage_path: str) -> bool:
    return storage_path.startswith(REPO_PREFIX)


def read_repo_template(storage_path: str) -> bytes:
    """Bytes of a built-in template; refuses paths outside the templates folder."""
    relative = storage_path.removeprefix(REPO_PREFIX)
    path = (TEMPLATES_ROOT / relative).resolve()
    if TEMPLATES_ROOT.resolve() not in path.parents or path.suffix != ".docx":
        raise ValueError("invalid built-in template path")
    return path.read_bytes()
