"""The only way the system talks to Gemini (rule 6: every AI call is logged).

`llm.py` wraps the Google Gen AI SDK: Pydantic response schemas, retries, a per-run
token budget and one `ops.llm_calls` row per call (model, prompt name + version,
tokens, cost, valid or not). Sealed mode (question papers): no prompt or response
text in logs or LangSmith (rule 5).
"""
