# 0006. Prompts and evals versioned in the repo

- Status: Accepted
- Date: 2026-11-27

## Context
Output quality depends on prompts. We need to know which prompt produced which draft and to compare versions before changing production behaviour.

## Decision
Prompts live in `packages/llm/src/viit_llm/prompts/<task>/v<N>.md`, each with a matching Pydantic response schema in `viit_schemas.llm`. Released versions are never edited; changes become a new version. `llm.py` records prompt name and version on every call. Eval scripts and synthetic datasets live in `evals/` and run in LangSmith on test data only.

## Consequences
- Prompt changes go through code review and CI like any other change.
- `ops.llm_calls` can be grouped by prompt version to compare cost and validity.
- No prompt editing in a UI or in LangSmith Hub.
