"""Response schema for prompt `question_paper_slots/v1` (slot-filling).

Python plans every slot (part, marks, unit, course outcome, Bloom's level) from the
blueprint; the model only writes question text for the slot ids it is given. There are no
marks, Bloom's, CO or unit fields here, so the model cannot get them wrong.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class SlotText(BaseModel):
    slot_id: str = Field(max_length=10)  # "A1", "B2" exactly as given
    text: str = Field(max_length=2000)


class QuestionPaperSlotsV1(BaseModel):
    questions: list[SlotText] = []


class QuestionPaperSlotsV2(QuestionPaperSlotsV1):
    """`question_paper_slots/v2`: same shape; the prompt adds the self-contained rule."""
