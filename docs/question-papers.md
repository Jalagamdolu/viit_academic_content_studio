# Module 2: question papers (sealed lane)

**Synthetic data only until a paid Gemini key is configured** (`GEMINI_KEY_TIER=paid`, rule 7).
`POST /offerings/{id}/question-papers/generate` with `synthetic: false` returns
`422 PAID_KEY_REQUIRED` on a free key.

## Flow
1. Faculty pick a blueprint (data in `exam.blueprints`, loaded from `supabase/seed/exam.blueprints.csv`;
   VIIT's real blueprint is open question #2) and a locked syllabus.
2. Worker `viit:paper_generate` (LangGraph, **no checkpointer**): one sealed call per part
   (`question_paper_part/v1`, bank examples from `exam.question_bank`) -> one blind sealed call
   tags Bloom's level + CO for every question (`question_tag/v1`) -> `viit_rules.blueprint.check_paper`
   decides (counts, marks, total, Bloom's mix, CO + unit coverage, duplicates; tagged values win) ->
   only failing parts are redrafted with the validator's reasons, max 2 rounds -> saved as a draft.
   Marks always come from the blueprint.
3. Owner edits; the server re-runs the checks on every save. Submit needs a passing report
   (backstopped in `app.apply_approval`). HoD approves (no self-approval, no editor-approval).
4. Approval queues `viit:paper_render`: placeholder template -> Gotenberg -> master DOCX + PDF in the
   private `sealed-papers` bucket (`exam.paper_outputs`). Release changes status only; papers are
   never sent to Drive or email.
5. `GET /question-papers/{id}/download`: master PDF stamped on every page with the downloader's email,
   time and log id; row in `exam.download_log`; `Cache-Control: no-store`.

## Who sees what
Owner faculty and their HoD only. IQAC and admin never see papers (API `Kind.EXAM` rules and RLS,
pgTAP `015_exam_lane`). Users cannot read the question bank.

## Sealed-lane rules
- Exam tables are written only by `worker_exam` (no `app`/`ops` usage) via `deps.exam_pool`.
  `worker_app` has no access to the `exam` schema.
- `ops.llm_calls` rows are `sealed`: metadata only (no prompt, no response, no reuse cache).
- Logs, audit rows, job args and job results carry ids and counts only. The e2e test
  (`apps/api/tests/test_question_papers_api.py`) plants a sentinel in every question and checks it
  never reaches `ops.*`, Procrastinate jobs or process output.
