"""Optional live test against the real Gemini API, on a SYNTHETIC syllabus only.

Skipped unless RUN_LIVE_GEMINI=1 and GEMINI_API_KEY are set. Never runs in CI.
Use synthetic or public syllabi only until VIIT approves real documents on the paid key.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from viit_llm.llm import LlmClient
from viit_llm.prompts import SYLLABUS_EXTRACTION_V1
from viit_llm.store import InMemoryCallStore
from viit_llm.transport import FilePart, GoogleGenAITransport
from viit_schemas.llm.syllabus_extraction import SyllabusExtractionV1

CASE = Path(__file__).resolve().parents[3] / "evals/datasets/syllabus_extraction/syn_ds"

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_LIVE_GEMINI") != "1" or not os.environ.get("GEMINI_API_KEY"),
    reason="live Gemini test: set RUN_LIVE_GEMINI=1 and GEMINI_API_KEY",
)


def test_live_extraction_of_synthetic_syllabus() -> None:
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    labels = json.loads((CASE / "labels.json").read_text(encoding="utf-8"))
    store = InMemoryCallStore()
    client = LlmClient(
        transport=GoogleGenAITransport(os.environ["GEMINI_API_KEY"]),
        store=store,
        run_token_budget=200_000,
    )
    model = os.environ.get("GEMINI_MODEL_EXTRACTION", "gemini-3.8-flash")
    result = asyncio.run(
        client.generate(
            SYLLABUS_EXTRACTION_V1,
            {},
            SyllabusExtractionV1,
            model=model,
            workflow_id=uuid4(),
            node="live_test",
            files=[FilePart((CASE / "syllabus.pdf").read_bytes(), "application/pdf")],
        )
    )
    got = result.value
    assert got.course_code == labels["course_code"]
    assert len(got.units) == len(labels["units"])
    assert len(got.course_outcomes) == len(labels["course_outcomes"])
    assert store.rows[-1].schema_valid and store.rows[-1].input_tokens > 0
