# Runbook

For the person running the studio. Setup details are in `README.md`; the AI wrapper in
`docs/llm.md`; release prerequisites in `docs/deploy-checklist.md`.

## Start
```powershell
npx supabase start -x studio,imgproxy,edge-runtime,logflare,vector,realtime,postgres-meta,supavisor,mailpit
docker compose up --build -d
```
- Web: http://localhost:8080 (`CADDY_HTTP_PORT`); health: http://localhost:8080/api/health.
- The worker needs `WORKER_DATABASE_URL` (role `worker_app`) and, for question papers,
  `WORKER_EXAM_DATABASE_URL` (role `worker_exam`). Without the second, paper jobs fail with
  `EXAM_LANE_NOT_CONFIGURED`; everything else works.
- Migrations: `npx supabase migration up` (local) / `npx supabase db push` (staging, prod).
  Nothing creates tables at startup.

## Stop
```powershell
docker compose down
npx supabase stop
```
- `docker compose down` is safe at any time: queued jobs stay in Postgres; a job that was
  running is retried by Procrastinate (or parked) and resumes from its LangGraph checkpoint.
- Never `docker compose down -v` or `supabase stop --no-backup` on a machine with real data:
  both delete volumes.
- Local test helper: stop the `viit-gotenberg-test` container when integration tests are done.

## Jobs: watch, resume, cancel
- **Admin -> Jobs** lists jobs the AI service stopped (`needs_attention`: busy, or every
  model in the chain out of daily quota). **Resume** requeues the same job; it continues
  from its checkpoint and reuses AI answers it already paid for.
- Daily quotas reset at **midnight US Pacific (13:30 IST, 12:30 IST in US summer time)**.
  Resuming earlier just parks the job again (no calls are sent to used-up models).
- What happened, by job: `ops.workflow_executions` (status, error code, result ids/counts);
  every AI call: `ops.llm_calls` (model that answered, tokens, cost, error code).
  Question paper calls are `sealed`: metadata only.
- A job that failed permanently (e.g. `NOT_AUTHORIZED`, `PREREQUISITES_NOT_MET`) is not
  resumable: fix the cause and start again from the page.
- Logs: `docker compose logs -f worker` (JSON; ids and counts only, never document text).

## Add a model to the chain
1. Check the model on Google's model list for the key, its thinking levels and its price.
2. Add its thinking levels to `packages/llm/src/viit_llm/models.py` (`THINKING_LEVELS`) and
   its price to `packages/llm/src/viit_llm/pricing.py` (with the date you read it). A model
   without a price fails the call with `LLM_NO_PRICE` (on purpose: rule 6 logs cost).
3. Put it in the chain for the task, in order of preference, in `.env`:
   `GEMINI_CHAIN_<TASK>=model-a,model-b,model-c`. Tasks: `EXTRACTION`, `CO_PO`, `LESSON_PLAN`,
   `RESOURCES`, `QUESTION_PAPER`, `QUESTION_TAG`, `NOTES`, `QUIZ`. Without a chain the task
   uses `GEMINI_MODEL_<TASK>` then `GEMINI_MODEL_<TASK>_FALLBACK`.
4. Restart the worker (`docker compose up -d worker`). No migration, no code release.
5. Run the module's eval before relying on it (`evals/README.md`, synthetic data only):
   `RUN_LIVE_GEMINI=1 uv run python evals/run_<module>_eval.py`.
- **Embeddings** (`GEMINI_EMBEDDING_MODEL`) are not a chain: changing the model means
  re-ingesting every course PDF (old and new vectors are not comparable), and the column is
  768-dimensional.
- **Real question papers** need `GEMINI_KEY_TIER=paid` (rule 7). Never set it on a free key.

## Backups (rule 8)
Database **and** storage buckets (`course-files`, `sealed-papers`). `infra/scripts/backup.sh`
is still a placeholder: until it exists, rely on Supabase backups for the database and copy
the buckets manually. See `docs/deploy-checklist.md`.
