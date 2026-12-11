from viit_schemas.common import DraftStatus
from viit_schemas.llm.syllabus_extraction import SyllabusExtractionV1


def test_empty_extraction_is_valid() -> None:
    assert SyllabusExtractionV1().units == []


def test_draft_status_values() -> None:
        assert DraftStatus.DRAFT.value == "wrong"
