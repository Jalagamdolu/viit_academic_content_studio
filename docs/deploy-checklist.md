# Production deploy checklist

Run through this for staging first, then production. Tick every line; anything you cannot
tick blocks the deploy. Owner: the VIIT technical owner, with the project lead.

## 1. Supabase project (Mumbai, `ap-south-1`)
- [ ] Separate projects for staging and production; never share keys between them.
- [ ] **Data API disabled in the Supabase dashboard** (Project Settings → Data API → disable).
      Verify: `curl https://<ref>.supabase.co/rest/v1/` does not return data.
- [ ] GraphQL (`pg_graphql`) disabled or not exposed.
- [ ] Migrations applied with the CLI only: `supabase link --project-ref <ref>` then `supabase db push`.
      Never edit the schema in the dashboard.
- [ ] `seed.sql` is **not** run (it is local/CI only).
- [ ] Database role passwords set once (see `docs/database-migrations.md`) and stored only in the VM `.env`.
- [ ] `select rolbypassrls, rolsuper from pg_roles where rolname in ('api_app','worker_app','worker_exam')` is all false.
- [ ] Storage buckets exist and are **private**: `course-files`, `sealed-papers`; no policies for `anon`/`authenticated`.
- [ ] Point-in-time recovery / backups enabled; **file backups too** (rule 8). Restore tested once.
- [ ] Network restrictions: database reachable only from the VM's IP (Database → Network restrictions).
- [ ] SSL enforcement on for database connections.

## 2. Auth
- [ ] **Google sign-in configured with the VIIT domain**: Google OAuth client (Workspace, internal),
      redirect URL `https://<ref>.supabase.co/auth/v1/callback`, provider enabled in Supabase.
- [ ] `ALLOWED_EMAIL_DOMAIN` set to the VIIT Workspace domain (TODO(VIIT) #6). The API refuses to
      start in production without it.
- [ ] Email/password sign-up **disabled** in production (Auth → Providers → Email: disable sign-ups).
- [ ] Site URL and redirect allow-list set to the production web URL only.
- [ ] JWT signing keys are asymmetric (ES256/RS256); `SUPABASE_JWT_ISSUER` matches the project.
- [ ] Real users created and roles assigned by the admin (no seed users).

## 3. Secrets and configuration (VM `.env`, never in git)
- [ ] `APP_ENV=production`, `LOG_LEVEL=INFO`.
- [ ] `DATABASE_URL` uses `api_app.<ref>` on the transaction pooler (port 6543); `WORKER_DATABASE_URL` uses `worker_app.<ref>`.
- [ ] `SUPABASE_STORAGE_KEY` (secret key) present only in the VM `.env`; rotated if ever exposed.
- [ ] `GEMINI_API_KEY` is the **paid** key (rule 7). Model ids and prices in `.env` checked against
      Google's model and pricing pages (see `docs/llm.md`).
- [ ] `LANGSMITH_TRACING=false` in production.
- [ ] `SENTRY_DSN` set; request bodies scrubbed (no document text, never exam data).
- [ ] `VITE_ENABLE_GOOGLE_SIGNIN=true` and the production publishable key in the web build.

## 4. VM and Docker
- [ ] OS patched; SSH key-only; firewall allows 80/443 only (plus SSH from admin IPs).
- [ ] `SITE_ADDRESS` set to the real domain so Caddy provisions HTTPS.
- [ ] `docker compose up -d --build`; all containers healthy; Gotenberg not published on any port.
- [ ] `/api/health` returns ok over HTTPS; `/docs` and `/openapi.json` return 404 in production.

## 5. Smoke test after deploy
- [ ] Sign in with a VIIT Google account; `/me` shows the right roles.
- [ ] A non-VIIT Google account gets "domain not allowed".
- [ ] Faculty can upload a (synthetic) syllabus, the job reaches done/needs_attention, review and confirm work.
- [ ] `ops.llm_calls` has a row with tokens and cost; logs contain no document text.
- [ ] HoD can read but not edit the faculty member's draft.

## 6. Rollback
- [ ] Previous image tags kept; `docker compose up -d` with the previous tag restores the app.
- [ ] Database changes are forward-only; a bad migration is fixed by a new migration.
