"""Versioned prompts stored as Markdown in `prompts/<task>/v<N>.md`.

A leading HTML comment (`<!-- ... -->`) is metadata for humans and is not sent to the
model. `{{name}}` placeholders are filled from `inputs`; unknown placeholders are errors.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

PROMPTS_DIR = Path(__file__).resolve().parent
_HEADER = re.compile(r"\A\s*<!--.*?-->\s*", re.S)
_PLACEHOLDER = re.compile(r"\{\{\s*([a-z_][a-z0-9_]*)\s*\}\}")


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

    def render(self, inputs: Mapping[str, str]) -> str:
        body = _HEADER.sub("", self.load(), count=1)

        def fill(match: re.Match[str]) -> str:
            key = match.group(1)
            if key not in inputs:
                raise KeyError(f"prompt {self.name}/{self.version} needs input {key!r}")
            return inputs[key]

        return _PLACEHOLDER.sub(fill, body).strip()


SYLLABUS_EXTRACTION_V1 = PromptRef("syllabus_extraction", "v1")
CO_PO_SUGGESTION_V1 = PromptRef("co_po_suggestion", "v1")
LESSON_PLAN_UNIT_V1 = PromptRef("lesson_plan_unit", "v1")
RESOURCE_RANK_V1 = PromptRef("resource_rank", "v1")
QUESTION_PAPER_PART_V1 = PromptRef("question_paper_part", "v1")
QUESTION_TAG_V1 = PromptRef("question_tag", "v1")
LECTURE_MATERIAL_V1 = PromptRef("lecture_material", "v1")
QUESTION_PAPER_SLOTS_V1 = PromptRef("question_paper_slots", "v1")
LECTURE_QUIZ_FIX_V1 = PromptRef("lecture_quiz_fix", "v1")
QUESTION_PAPER_SLOTS_V2 = PromptRef("question_paper_slots", "v2")
