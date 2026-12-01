"""Response schema for prompt `lecture_material/v1` (also the stored, faculty-editable content).

The model writes text and cites retrieved excerpts by their keys ("S1", "S2", ...). It never
writes links, page numbers or document names: the system maps each key back to the stored
chunk. Counts (sections, slides, questions) are checked in Python (viit_rules.materials).
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class NoteSection(BaseModel):
    heading: str = Field(max_length=200)
    body: str = Field(max_length=6000)
    cites: list[str] = []


class Slide(BaseModel):
    title: str = Field(max_length=200)
    bullets: list[str] = Field(default=[], max_length=12)
    cites: list[str] = []


class QuizQuestion(BaseModel):
    question: str = Field(max_length=1000)
    options: list[str] = Field(max_length=6)
    answer_index: int
    explanation: str = Field(default="", max_length=1000)
    cites: list[str] = []


class LectureMaterialV1(BaseModel):
    notes: list[NoteSection] = []
    slides: list[Slide] = []
    quiz: list[QuizQuestion] = []


class QuizFixV1(BaseModel):
    """Response schema for `lecture_quiz_fix/v1`: replacement questions only."""

    questions: list[QuizQuestion] = []
