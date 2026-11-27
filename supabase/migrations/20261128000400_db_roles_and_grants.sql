-- Phase 2: database login roles and table grants.
--
--   api_app     LOGIN, NOINHERIT, member of `authenticated`. It has no privileges of its
--               own: every request runs `SET LOCAL ROLE authenticated` with the user's JWT
--               claims, so RLS applies (viit_core.db.user_transaction).
--   worker_app  LOGIN. Explicit grants on app / ops / procrastinate. No exam, no BYPASSRLS.
--   worker_exam LOGIN. No grants yet; Module 2 gives it exam-only grants.
--   anon        nothing anywhere (the Data API is off).
--
-- Passwords are NOT set here. Local: supabase/seed.sql. Staging/production: set once by
-- the technical owner (see docs/database-migrations.md), stored only in the VM's .env.

do $$
begin
  if not exists (select from pg_roles where rolname = 'api_app') then
    create role api_app with login noinherit nobypassrls nocreatedb nocreaterole;
  end if;
  if not exists (select from pg_roles where rolname = 'worker_app') then
    create role worker_app with login noinherit nobypassrls nocreatedb nocreaterole;
  end if;
  if not exists (select from pg_roles where rolname = 'worker_exam') then
    create role worker_exam with login noinherit nobypassrls nocreatedb nocreaterole;
  end if;
end;
$$;

grant authenticated to api_app;

-- Lets the migration owner impersonate these roles in pgTAP tests (SET ROLE only;
-- postgres does not inherit their privileges).
grant api_app, worker_app, worker_exam to postgres with inherit false, set true;

-- ---------------------------------------------------------------- schema usage
revoke all on schema app, ops, exam from anon, authenticated, api_app, worker_app, worker_exam;
grant usage on schema app, ops to authenticated, worker_app;

-- ---------------------------------------------------------------- authenticated (api_app per request)
grant select on all tables in schema app to authenticated;

grant insert, update, delete on
  app.departments, app.programs, app.regulations,
  app.academic_calendars, app.calendar_days,
  app.courses, app.course_offerings, app.user_roles, app.templates,
  app.program_outcomes, app.pso,
  app.source_documents, app.syllabus_versions, app.units, app.topics,
  app.course_outcomes, app.co_po_mappings, app.lesson_sessions
to authenticated;

-- Lesson plan status changes only through app.approvals (trigger), never by UPDATE.
grant insert, delete on app.lesson_plans to authenticated;
grant update (syllabus_version_id) on app.lesson_plans to authenticated;

-- Approvals are append-only history.
grant insert on app.approvals to authenticated;

-- Profiles are created by the auth.users trigger; only these columns are editable.
grant update (full_name, active) on app.profiles to authenticated;

-- output_versions: read-only for users (the worker renders them).

grant select, insert on ops.audit_log to authenticated;
grant select on ops.workflow_executions, ops.llm_calls to authenticated;

-- ---------------------------------------------------------------- worker_app
grant select on all tables in schema app to worker_app;

grant update (parse_status) on app.source_documents to worker_app;
grant insert, update on app.syllabus_versions to worker_app;
grant insert, update, delete on
  app.units, app.topics, app.course_outcomes, app.co_po_mappings, app.lesson_sessions
to worker_app;
grant insert on app.lesson_plans to worker_app;
grant update (syllabus_version_id) on app.lesson_plans to worker_app;
grant insert on app.output_versions to worker_app;

grant insert on ops.audit_log to worker_app;
grant select, insert on ops.llm_calls to worker_app;
grant select, insert, update on ops.workflow_executions to worker_app;

grant usage on all sequences in schema ops to authenticated, worker_app;

-- worker_exam: deliberately nothing until Module 2.
