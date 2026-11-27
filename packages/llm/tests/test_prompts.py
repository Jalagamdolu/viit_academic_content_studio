from viit_llm.llm import record_for
from viit_llm.prompts import PromptRef


def test_placeholder_prompt_loads() -> None:
    assert "syllabus" in PromptRef("syllabus_extraction", "v1").load()


def test_record_captures_prompt_version() -> None:
    rec = record_for(PromptRef("syllabus_extraction", "v1"), model="gemini-test")
    assert (rec.prompt_name, rec.prompt_version) == ("syllabus_extraction", "v1")
