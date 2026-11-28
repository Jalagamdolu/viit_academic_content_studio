-- Phase 3: syllabus upload -> extraction -> faculty confirm.

-- ================================================================ storage
-- Private bucket for course material. No storage.objects policies for anon/authenticated:
-- only the API and worker (server-side Storage key) can read or write. Size and type limits
-- here are a second line behind the API's own validation.
insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values (
  'course-files', 'course-files', false, 20971520,
  array['application/pdf', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document']
)
on conflict (id) do update
  set public = false,
      file_size_limit = excluded.file_size_limit,
      allowed_mime_types = excluded.allowed_mime_types;

-- ================================================================ source documents
alter table app.source_documents
  add column original_filename text,
  add column pdf_storage_path text,           -- the PDF used for extraction (= storage_path for PDFs)
  add column page_count integer check (page_count >= 0),
  add column text_chars integer check (text_chars >= 0),  -- pdfplumber text-layer size
  add column is_scanned boolean;

grant update (parse_status, pdf_storage_path, page_count, text_chars, is_scanned)
  on app.source_documents to worker_app;

-- ================================================================ syllabus versions
alter table app.syllabus_versions
  add column validation_report jsonb,          -- viit_rules.syllabus report (issues + passed)
  add column llm_call_id bigint references ops.llm_calls (id) on delete set null,
  add column extracted_course_code text,
  add column extracted_course_title text,
  add column printed_total_hours numeric(6, 1) check (printed_total_hours >= 0),
  add column textbooks text[] not null default '{}',
  add column reference_books text[] not null default '{}',
  add column confirmed_at timestamptz,
  add column confirmed_by uuid references app.profiles (id) on delete set null;
create index syllabus_versions_llm_call_id_idx on app.syllabus_versions (llm_call_id);

-- A locked version is immutable for everyone; confirming requires a passing report.
create function app.guard_syllabus_version()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  if tg_op = 'UPDATE' and old.status = 'locked' then
    raise exception 'syllabus version % is locked; create a new version', old.version
      using errcode = '42501';
  end if;
  if tg_op = 'DELETE' then
    if old.status <> 'draft' then
      raise exception 'only draft syllabus versions can be deleted' using errcode = '42501';
    end if;
    return old;
  end if;
  if new.status <> 'draft' and (tg_op = 'INSERT' or old.status = 'draft') then
    if coalesce((new.validation_report ->> 'passed')::boolean, false) is not true then
      raise exception 'syllabus cannot be confirmed: validation has errors' using errcode = '23514';
    end if;
  end if;
  return new;
end;
$$;

create trigger guard_syllabus_version
  before update or delete on app.syllabus_versions
  for each row execute function app.guard_syllabus_version();

-- Children of a locked syllabus are immutable for everyone too.
create function app.guard_syllabus_children()
returns trigger
language plpgsql
set search_path = ''
as $$
declare
  sv uuid;
begin
  if tg_table_name in ('units', 'course_outcomes') then
    if tg_op = 'DELETE' then sv := old.syllabus_version_id; else sv := new.syllabus_version_id; end if;
  else
    if tg_op = 'DELETE' then sv := app.unit_syllabus_version_id(old.unit_id);
    else sv := app.unit_syllabus_version_id(new.unit_id); end if;
  end if;
  if app.syllabus_status_of(sv) = 'locked' then
    raise exception 'syllabus is locked' using errcode = '42501';
  end if;
  if tg_op = 'DELETE' then return old; end if;
  return new;
end;
$$;

create trigger guard_syllabus_children before insert or update or delete on app.units
  for each row execute function app.guard_syllabus_children();
create trigger guard_syllabus_children before insert or update or delete on app.topics
  for each row execute function app.guard_syllabus_children();
create trigger guard_syllabus_children before insert or update or delete on app.course_outcomes
  for each row execute function app.guard_syllabus_children();

-- ================================================================ drafts may be imperfect
-- An extracted draft is stored exactly as extracted, even when it breaks the rules
-- (missing or repeated unit numbers, duplicate CO codes, odd hours). The rules engine
-- reports each problem; a version can only be confirmed once the report passes
-- (guard_syllabus_version), so locked versions are always clean.
alter table app.units alter column number drop not null;
alter table app.units drop constraint units_number_check;
alter table app.units drop constraint units_syllabus_number_key;
alter table app.units alter column planned_hours type numeric(7, 1);
alter table app.units drop constraint units_planned_hours_check;
create index units_syllabus_version_position_idx on app.units (syllabus_version_id, position);
alter table app.topics alter column planned_hours type numeric(7, 1);
alter table app.topics drop constraint topics_planned_hours_check;
alter table app.course_outcomes drop constraint course_outcomes_syllabus_code_key;
create index course_outcomes_syllabus_version_idx on app.course_outcomes (syllabus_version_id, position);

-- ================================================================ llm_calls: reuse cache columns
alter table ops.llm_calls
  add column item_key text not null default '',
  add column attempt smallint not null default 1 check (attempt >= 1),
  add column response jsonb,                    -- validated response; never stored when sealed
  add constraint llm_calls_sealed_no_text check (not sealed or response is null);
create index llm_calls_reuse_idx on ops.llm_calls (workflow_id, node, item_key, attempt)
  where schema_valid and response is not null;

-- ================================================================ workflow executions (jobs)
alter table ops.workflow_executions drop constraint workflow_executions_status_check;
alter table ops.workflow_executions
  add constraint workflow_executions_status_check
    check (status in ('queued', 'running', 'needs_attention', 'failed', 'done', 'cancelled')),
  add column source_document_id uuid references app.source_documents (id) on delete set null,
  add column idempotency_key text unique,
  add column attempts integer not null default 0,
  add column result jsonb not null default '{}'::jsonb;  -- ids and counts only
create index workflow_executions_source_document_id_idx on ops.workflow_executions (source_document_id);

-- The extraction run that produced a version (one version per run: makes retries idempotent).
alter table app.syllabus_versions
  add column workflow_execution_id uuid unique references ops.workflow_executions (id) on delete set null;

-- ================================================================ enqueue (API -> worker)
-- The API runs as `authenticated`, which has no access to the procrastinate schema. This
-- function is the only way it can queue work: it checks the caller may write the
-- offering's content, records the execution, and defers exactly one task with a
-- queueing lock per document. Re-using an idempotency key returns the existing job.
create function app.enqueue_syllabus_extract(p_source_document_id uuid, p_idempotency_key text)
returns table (execution_id uuid, job_id bigint, created boolean)
language plpgsql
security definer
set search_path = procrastinate, pg_catalog
as $$
declare
  doc_offering uuid;
  existing record;
  new_execution uuid;
  new_job bigint;
  lock_key text := 'syllabus_extract:' || p_source_document_id::text;
begin
  select d.offering_id into doc_offering from app.source_documents d where d.id = p_source_document_id;
  if not found then
    raise exception 'source document not found' using errcode = '23503';
  end if;
  if not app.can_write_offering_content(doc_offering) then
    raise exception 'not allowed' using errcode = '42501';
  end if;

  select w.id, w.job_id into existing
    from ops.workflow_executions w where w.idempotency_key = p_idempotency_key;
  if found then
    return query select existing.id, existing.job_id, false;
    return;
  end if;

  insert into ops.workflow_executions
    (graph, status, requested_by, offering_id, source_document_id, idempotency_key)
  values
    ('syllabus_extract', 'queued', app.current_user_id(), doc_offering, p_source_document_id, p_idempotency_key)
  returning id into new_execution;

  select (procrastinate_defer_jobs_v2(array[
    row('default', 'viit:syllabus_extract', 0, lock_key, lock_key,
        jsonb_build_object('source_document_id', p_source_document_id, 'execution_id', new_execution),
        null, null)::procrastinate_job_to_defer_v2
  ]))[1] into new_job;

  update ops.workflow_executions set job_id = new_job where id = new_execution;
  return query select new_execution, new_job, true;
end;
$$;
revoke execute on function app.enqueue_syllabus_extract(uuid, text) from public;
grant execute on function app.enqueue_syllabus_extract(uuid, text) to authenticated;
