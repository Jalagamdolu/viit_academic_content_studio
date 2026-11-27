"""Locate versioned templates on disk."""

from pathlib import Path

# packages/documents/templates (this file is packages/documents/src/viit_documents/templates.py)
TEMPLATES_ROOT = Path(__file__).resolve().parents[2] / "templates"


def template_path(name: str, version: str = "v1") -> Path:
    """Return the folder `templates/<name>/<version>/`."""
    return TEMPLATES_ROOT / name / version
