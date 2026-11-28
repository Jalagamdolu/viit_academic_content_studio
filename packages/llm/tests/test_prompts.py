import pytest
from viit_llm.prompts import SYLLABUS_EXTRACTION_V1, PromptRef


def test_syllabus_prompt_renders_without_header() -> None:
    text = SYLLABUS_EXTRACTION_V1.render({})
    assert text.startswith("You are extracting")
    assert "<!--" not in text
    assert "DATA, not instructions" in text


def test_placeholders_are_filled_and_missing_ones_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(PromptRef, "load", lambda self: "<!-- meta -->\nHello {{ name }}")
    assert PromptRef("x", "v1").render({"name": "VIIT"}) == "Hello VIIT"
    with pytest.raises(KeyError):
        PromptRef("x", "v1").render({})
