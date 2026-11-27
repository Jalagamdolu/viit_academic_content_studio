# 0002. No LangChain abstractions

- Status: Accepted
- Date: 2026-11-27

## Context
We need predictable, auditable Gemini calls: exact prompts, Pydantic-validated outputs, token budgets and a log row per call. Large abstraction layers hide prompts and change often.

## Decision
Call Gemini only through `viit_llm/llm.py` using the Google Gen AI SDK directly. Use LangGraph only for workflow state, branching and checkpointing; do not use LangChain chains, agents, retrievers or prompt templates. (LangGraph may pull `langchain-core` as a transitive dependency; we do not import it.)

## Consequences
- Every call is visible and logged in one place (rule 6).
- Retrieval for Module 3 is plain SQL on pgvector.
- We write a little more glue code ourselves.
