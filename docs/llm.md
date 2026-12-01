# LLM calls (Gemini)

Every AI call goes through `packages/llm/src/viit_llm/llm.py` (`LlmClient.generate`). Nothing
else in the codebase may import the Google Gen AI SDK.

```python
result = await llm.generate(
    PromptRef("syllabus_extraction", "v1"),  # prompts/<task>/v<N>.md
    {},  # {{placeholders}} for the prompt
    SyllabusExtractionV1,  # Pydantic response schema (viit_schemas.llm)
    model=settings.gemini_model_extraction,  # one model id per task, from config
    workflow_id=execution_id,  # ops.workflow_executions.id
    node="syllabus_extract",
    item_key=str(source_document_id),  # what this call is about (for the reuse cache)
    attempt=1,  # logical attempt (e.g. repair loop), not transport retries
    sealed=False,  # True for the exam lane
    files=[FilePart(pdf_bytes, "application/pdf")],
)
result.value  # validated SyllabusExtractionV1
result.call_id  # ops.llm_calls.id
```

## Guarantees
| Concern | Behaviour |
|---|---|
| Output | SDK response schema + Pydantic validation. Invalid → re-ask once with the validation errors (paths and messages only, never input values) → else `LLM_INVALID_JSON`. |
| Retries | Only 429 / 5xx / timeouts. Exponential backoff with full jitter (1 s, 2 s, 4 s… capped at 30 s); a server `RetryInfo.retryDelay` hint is honoured (capped at 60 s). Max 4 attempts → `LLM_UNAVAILABLE` (transient: the job may retry). Other 4xx → `LLM_REQUEST_REJECTED`, no retry. |
| Budget | Before each call, tokens already used by the workflow (`ops.llm_calls`) are compared with `LLM_RUN_TOKEN_BUDGET` → `LLM_BUDGET_EXCEEDED`. |
| Reuse | A valid stored response for (workflow_id, node, item_key, attempt) is reused, so a job retried after a crash does not call (or pay) twice. |
| Logging | One `ops.llm_calls` row per call: model, prompt name/version, input/output/thinking tokens, latency, cost, schema_valid, error_code, retry_count, sealed. Logs carry ids and counts only. |
| Sealed | `sealed=True`: no prompt/response text in logs, no stored response (DB constraint), no reuse, no tracing. |

## Models and prices
- Model ids come from config, one per task: `GEMINI_MODEL_EXTRACTION` (default `gemini-3.8-flash`).
  Always a **stable** id, never `-preview` / `-exp`.
- **Check model names:** https://ai.google.dev/gemini-api/docs/models (look for the "Stable" badge).
- **Check prices:** https://ai.google.dev/gemini-api/docs/pricing (paid tier, Standard).
- Prices live in `packages/llm/src/viit_llm/pricing.py`, dated, newest first. Read on 2026-11-27:

| Model | Input / 1M | Output (incl. thinking) / 1M | From |
|---|---|---|---|
| gemini-3.8-flash | $0.75 | $3.75 | until 2026-12-31 |
| gemini-3.8-flash | $1.50 | $7.50 | 2027-01-01 |
| gemini-3.6-flash | same as 3.8 | | |

PDF input is billed as DOCUMENT tokens at the image rate (same as the input rate for these models).
**Re-verify before relying on cost figures**, and update the table when Google changes it.
Production uses the **paid** key only (rule 7).

## Model chain (fallbacks)
Each task has an **ordered chain** of models: `GEMINI_CHAIN_<TASK>` (comma-separated), or, when
that is not set, `GEMINI_MODEL_<TASK>` followed by `GEMINI_MODEL_<TASK>_FALLBACK`. When a model
answers **503 (overloaded / "high demand")**, the wrapper makes 2 quick sub-second retries,
then moves that call to the next available model in the chain. Other 429s and 5xx do not move
it. `ops.llm_calls.model` is the model that answered; `requested_model` is the chain's first.

Free-tier development chain (local `.env` only, synthetic data only):

```
GEMINI_CHAIN_EXTRACTION=gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-3.6-flash,gemini-3.8-flash
GEMINI_CHAIN_CO_PO=...same...,groq:openai/gpt-oss-120b
GEMINI_CHAIN_LESSON_PLAN=...same...,groq:openai/gpt-oss-120b
GEMINI_CHAIN_NOTES=...same...,groq:openai/gpt-oss-120b
```

Flash-Lite comes first since 1 Dec 2026. In a side-by-side lesson plan on synthetic TST101
(13:32 IST), gemini-3.6-flash and gemini-3.5-flash-lite were equal on what the rules measure:
57 sessions, 45 teaching, all filled, all 5 COs, 0 errors, 0 warnings. 3.6-flash cited
references in 45/45 sessions (Flash-Lite 44) and used one more teaching method; Flash-Lite named
the topic in 37 objectives (3.6-flash 34). With no quality gap, the cheaper models with the larger
free quota go first and 3.6/3.8 are kept as fallbacks. Groq is last and never gets PDFs, so
extraction has no Groq rung. This is the dev `.env` only; the committed defaults are unchanged.

The Flash-Lite models were checked against the key's model list (2026-11-30); prices and
thinking levels are in `pricing.py` / `models.py` (all verified against the pricing page on
2026-12-01).
While retrying, the job shows `status_detail = 'llm_busy'` ("AI service busy, retrying" in the UI).

**Live runs so far (free tier, Nov 2026):** `gemini-3.8-flash` answered almost nothing. It was
overloaded (503) or out of its daily quota in every live run, and `gemini-3.6-flash` (as the
fallback) did the work. For local demos on the free key the local `.env` uses the chain
above (Flash-Lite first, then 3.6 and 3.8; the free quota is per model). The committed default (3.8 primary) stays
until we can measure both on a paid key; then we decide from `ops.llm_calls` success rates.

## Quota guard (per model)
A **daily-quota** error (HTTP 429 whose body carries a `google.rpc.QuotaFailure` with a per-day
quota id, e.g. `GenerateRequestsPerDayPerProjectPerModel-FreeTier`) is not a 503 and is treated
differently from every other failure. Free quotas are **per model**, so:
- that request is **not retried**; one `ops.llm_calls` row with `error_code =
  LLM_QUOTA_EXHAUSTED` records it (with the model that refused);
- **that model** is marked exhausted until the next reset (**midnight Pacific**, DST-aware)
  and the call moves to the next model in the chain. Later calls skip it without sending a
  request. Exhaustion is read back from `ops.llm_calls` (quota errors since the last reset),
  so another worker process or a restarted worker does not spend a request rediscovering it;
- only when **every** model in the chain is exhausted does the call fail with
  `LLM_QUOTA_EXHAUSTED`, and the job is **parked** as `needs_attention` without using up its
  Procrastinate retries. Nothing is sent once the whole chain is known to be used up.

The run keeps its LangGraph checkpoint and its valid `llm_calls`, so once the quota resets
(midnight Pacific for Gemini) requeueing the same Procrastinate job resumes it: finished units
are not called again.

**Parallel units (lesson plans) never lose paid work.** A unit whose Gemini call fails does
not raise inside the parallel step (that would cancel sibling units mid-request: paid for,
then lost, then paid for again on resume). It records the failure in the graph state; units
already in flight finish and are checkpointed with their `llm_calls` rows. Units still
waiting for a request slot skip their call once the quota is known to be used up
(`LlmClient.generate(go_ahead=..., on_daily_quota=...)`; a skipped call sends nothing and is
not logged). After the join, the `park` node raises the failure; on resume only the failed
units are sent again. The same path handles `LLM_UNAVAILABLE` (the job is retried).

**Resume** (admin only): the web page *Stopped jobs* (`/admin/jobs`) lists jobs stopped with
`LLM_QUOTA_EXHAUSTED` or `LLM_UNAVAILABLE` (`GET /jobs/resumable`). *Resume*
(`POST /jobs/{id}/resume` -> SQL `app.resume_job`) puts the **same** Procrastinate row back to
`todo` with fresh attempts. A parked job returned normally, so Procrastinate shows it as
`succeeded`, which its own retry function does not accept. The execution goes back to `queued`.
Its args still carry the execution id (= LangGraph thread id), so the run continues from its
checkpoint. Every resume writes `job.resume` to `ops.audit_log`. Other error codes and jobs
that are already queued are refused (409).

Ordinary 429s (per-minute rate limits) are still retried with backoff and the server's retry
hint; 503 (overloaded) still falls back as described above. `LLM_MAX_CONCURRENCY` (default 2)
caps Gemini requests in flight per worker process, so fan-out workflows do not burst the
per-minute limit.

**Development needs a paid-tier key.** The free tier allows about 20 requests per model per day:
enough for a couple of test runs, not for development (one lesson plan is ~5 calls, plus
extraction and CO–PO). Production must use the paid key (rule 7); the free tier also has
different data-use terms.

## Groq (dev only)
A last rung for **development on synthetic data**, when the free Gemini quotas are used up.
Chain entries are `groq:<model>`, e.g.
`GEMINI_CHAIN_QUESTION_PAPER=gemini-3.6-flash,gemini-3.5-flash-lite,groq:openai/gpt-oss-120b`
(and `GROQ_API_KEY` in `.env`). Code: `viit_llm/groq.py`.
- **Model:** `openai/gpt-oss-120b`, listed under Groq's strict structured-output models
  (strict `json_schema`, constrained decoding; read 2026-12-01). Limits from Groq's
  rate-limit table: **30 RPM, 1K RPD, 8K TPM, 200K TPD**. The page doesn't say whether
  that table is the Free or the Developer plan, so check the console's Limits page for your key.
- **Transport:** OpenAI-compatible `POST {GROQ_BASE_URL}/chat/completions` over httpx (no SDK),
  `response_format.json_schema.strict = true`. The Pydantic schema is converted for strict mode
  ($refs inlined, every field required, `additionalProperties: false`, length/range keywords
  dropped). Pydantic still validates the reply and the repair loop is unchanged. A
  `json_validate_failed` 400 is handed to that loop as invalid output.
- **Rate limits:** `x-ratelimit-*-tokens` headers are per minute: when the next request would
  not fit, the call **waits for the window** (max 65 s) instead of failing. A per-minute 429 is
  waited out (`retry-after`). A per-day 429 (RPD/TPD, or `retry-after` > 65 s) is a daily-quota
  error, so the existing quota guard skips the model until the next reset.
- **Never:** PDF input (extraction; config refuses `groq:` in `GEMINI_CHAIN_EXTRACTION`),
  embeddings, data marked non-synthetic (question papers pass `synthetic`; real ones need a
  paid key anyway), `GEMINI_KEY_TIER=paid` or `APP_ENV=production` (config refuses to start).
- **Logging:** `ops.llm_calls.model` keeps the `groq:` prefix and `provider` = `groq`
  (generated column); cost is $0 (free tier).

## Embeddings (Module 3)
`LlmClient.embed(texts, model=..., dim=..., task_type=...)` batches 50 texts per request through the
same transport, retries transient errors, honours the quota guard (a daily-quota 429 marks the
embeddings model exhausted), and writes one `ops.llm_calls` row per request (`prompt_name =
'embedding'`, `prompt_version = '<task_type>-<dim>'`, tokens estimated as characters / 4, price
$0.15 per 1M input tokens, verified 2026-12-01). There is no chain for embeddings: changing the model means re-ingesting every PDF
(vectors from different models are not comparable).

## Thinking level
Gemini 3.x Flash uses `thinking_level` (https://ai.google.dev/gemini-api/docs/thinking):
`gemini-3.8-flash` supports low / medium / high (default medium, no minimal);
`gemini-3.6-flash` supports minimal / low / medium / high. Configure per task with
`GEMINI_THINKING_<TASK>`; `viit_llm.models.resolve_thinking_level` maps an unsupported level to
the nearest supported one (so `minimal` is sent as `low` to 3.8).

Extraction eval (3 synthetic syllabi, live, 2026-11-28) — all runs 3/3 exact:

| Model | Thinking | Thinking tokens | Eval cost |
|---|---|---|---|
| gemini-3.8-flash | default (medium) | 2,250 | $0.0139 |
| gemini-3.8-flash | low | 0 | $0.0083 |
| gemini-3.6-flash | default (medium) | 4,260 | $0.0215 |
| gemini-3.6-flash | minimal | 0 | $0.0061 |

So extraction runs with `GEMINI_THINKING_EXTRACTION=minimal` (3.8 gets `low`, the fallback gets
`minimal`): about 40% cheaper on 3.8 and 72% on 3.6, at the same accuracy. Re-run
`uv run python evals/run_eval.py --thinking <level>` before changing it.

## Adding a new AI task
1. `packages/llm/src/viit_llm/prompts/<task>/v1.md` (header comment with name, version, schema).
2. Response schema `viit_schemas.llm.<task>.<Task>V1` (all fields nullable; no business limits).
3. Rules in `viit_rules` decide validity, with exact reasons and paths.
4. Fake-transport tests with valid / invalid / partial fixtures; an eval in `evals/`.
5. A new prompt version never edits a released one (ADR 0006).
