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
  from its checkpoint and reuses AI answers it already paid for. **Close** marks a stopped
  job that nobody will resume as `cancelled` (status only: error code, times, checkpoint and
  the audit trail are kept; audit action `job.close`).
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
Database **and** files. Run from the repo root (Git Bash or WSL), with the local stack up:
```sh
infra/scripts/backup.sh                       # dev database `postgres` -> var/backups/<UTC ts>/
infra/scripts/restore.sh var/backups/<ts> --target viit_restore   # into a FRESH database
```
- A backup holds `db.dump` (data of schemas app, ops, exam, procrastinate), `auth.dump`
  (auth.users + identities, which profiles depend on), `files/<bucket>/...` (every private
  bucket, incl. `sealed-papers`) and `manifest.json` (row count per table, sha256 per file).
- Restore builds a fresh database from `supabase/migrations`, loads the data, and checks
  every row count and file hash against the manifest (exit 1 on any mismatch). It refuses
  `--target postgres` unless `--allow-dev`. `--upload` also puts the files back into Storage.
- **The folder contains exam data.** The scripts print counts and hashes only, never rows or
  sealed file names. `var/` is git-ignored; move backups off the VM encrypted (where: VIIT).
- Tested: `apps/api/tests/test_ops_scripts.py` (backup -> fresh DB -> restore -> counts match).

## Users and roles from a CSV
```sh
infra/scripts/import_users people.csv            # dry run: prints what would change
infra/scripts/import_users people.csv --apply    # writes (one transaction)
```
- Header `email,name,department,role`; role is faculty, hod, iqac or admin; department is a
  code from `app.departments` (required for faculty and hod, empty = institution-wide).
  One row per role (repeat the email for hod + faculty).
- Any unknown role or department, a bad email, or (when `ALLOWED_EMAIL_DOMAIN` is set) another
  domain rejects the whole file; nothing is written.
- Idempotent: existing users and roles are kept as they are; nothing is ever removed (remove a
  role with a reviewed SQL change). New people sign in with Google using the same email.
