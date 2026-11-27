"""Versioned prompts stored as Markdown in `prompts/<task>/v<N>.md`."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

PROMPTS_DIR = Path(__file__).resolve().parent


@dataclass(frozen=True)
class PromptRef:
    """Identifies one prompt version. Its name and version are recorded on every call."""

    name: str
    version: str

    @property
    def path(self) -> Path:
        return PROMPTS_DIR / self.name / f"{self.version}.md"

    def load(self) -> str:
        return self.path.read_text(encoding="utf-8")
