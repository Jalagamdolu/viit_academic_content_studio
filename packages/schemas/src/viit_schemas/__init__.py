"""Pydantic models shared by the API, the worker and the LLM wrapper.

Convention: every prompt in `viit_llm/prompts/<task>/v<N>.md` has a matching
response model in `viit_schemas.llm.<task>` named `<Task>V<N>`
(e.g. `SyllabusExtractionV1`).
"""
