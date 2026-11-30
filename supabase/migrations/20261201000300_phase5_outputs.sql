-- Phase 5: template versions + lint, rendered outputs (DOCX/PDF) and Drive delivery,
-- course files (approval state machine), render/deliver jobs queued by approvals.

-- ================================================================ templates
-- One row per template version. Built-in placeholders live in the repo ("repo:" paths);
-- uploaded versions live in the private course-files bucket. Only a linted version can be
-- active, one active version per type; old versions are kept (outputs reference them).
alter table app.templates
  add column sha256 text check (sha256 ~ '^[0-9a-f]{64}$'),
  add column original_filename text,
  add column lint_report jsonb,
  add column lint_passed boolean not null default false,
  add column uploaded_by uuid references app.profiles (id) on delete set null,
  add column activated_at timestamptz,
  add column activated_by uuid references app.profiles (id) on delete set null;
-- Versions from before the lint existed were never checked: deactivate them (the built-in
-- placeholders inserted below become the active versions).
update app.templates set active = false where active;
alter table app.templates
  add constraint templates_type_check check (name in ('lesson_plan', 'course_file')),
  add constraint templates_version_check check (version ~ '^v[0-9]{1,4}$'),
  add constraint templates_active_needs_lint check (not active or lint_passed);
create index templates_uploaded_by_idx on app.templates (uploaded_by);
create index templates_activated_by_idx on app.templates (activated_by);

-- Placeholders shipped with the code (packages/documents/templates/<type>/v1/template.docx),
-- watermarked "SAMPLE - replace with VIIT template". TODO(VIIT) #2: the real templates.
insert into app.templates (id, name, version, storage_path, active, lint_passed, activated_at)
values
  ('7e000000-0000-4000-8000-000000000001', 'lesson_plan', 'v1', 'repo:lesson_plan/v1/template.docx', true, true, now()),
  ('7e000000-0000-4000-8000-000000000002', 'course_file', 'v1', 'repo:course_file/v1/template.docx', true, true, now())
-- databases seeded before this migration already have 7e..01 (the old seed's placeholder row)
on conflict (id) do update
  set storage_path = excluded.storage_path, active = true, lint_passed = true,
      activated_at = excluded.activated_at;

-- Admin writes go through the API (upload -> lint -> insert; activate). Columns the client
-- may change after the insert: only activation.
revoke update, delete on app.templates from authenticated;
grant update (active, activated_at, activated_by) on app.templates to authenticated;

-- ================================================================ output_versions
-- Unique per (entity, entity version, template version): re-rendering is a no-op; a new
-- template version makes a new row. Drive ids are stored so a re-release updates the same
-- Drive file (a new revision) instead of creating another one.
alter table app.output_versions
  drop constraint output_versions_entity_version_key;
alter table app.output_versions
  add constraint output_versions_entity_template_key unique (entity_type, entity_id, version, template_id);
alter table app.output_versions rename column sha256 to docx_sha256;
alter table app.output_versions
  add column pdf_sha256 text check (pdf_sha256 ~ '^[0-9a-f]{64}$'),
  add column template_version text,
  add column template_sha256 text check (template_sha256 ~ '^[0-9a-f]{64}$'),
  add column workflow_execution_id uuid references ops.workflow_executions (id) on delete set null,
  add column drive_folder_path text,
  add column drive_docx_file_id text,
  add column drive_pdf_file_id text,
  add column drive_pdf_link text,
  add column delivered_at timestamptz;
create index output_versions_entity_idx on app.output_versions (entity_type, entity_id, version);
create index output_versions_workflow_execution_id_idx on app.output_versions (workflow_execution_id);
create index output_versions_created_by_idx on app.output_versions (created_by);

grant update (drive_folder_path, drive_docx_file_id, drive_pdf_file_id, drive_pdf_link, delivered_at)
  on app.output_versions to worker_app;
create policy worker_update on app.output_versions for update to worker_app
  using (true) with check (true);

-- ================================================================ course files
create table app.course_files (
  id uuid primary key default gen_random_uuid(),
  offering_id uuid not null references app.course_offerings (id) on delete cascade,
  version integer not null default 1 check (version > 0),
  -- Changed only by inserting into app.approvals (see app.apply_approval()).
  status app.approval_state not null default 'draft',
  -- Built only from final parts (checked by app.guard_course_file()).
  syllabus_version_id uuid references app.syllabus_versions (id) on delete restrict,
  co_po_matrix_id uuid references app.co_po_matrices (id) on delete restrict,
  lesson_plan_id uuid references app.lesson_plans (id) on delete restrict,
  checklist jsonb not null default '{}',  -- viit_rules.course_file report at the last refresh
  created_by uuid references app.profiles (id) on delete set null,
  last_edited_by uuid references app.profiles (id) on delete set null,
  edited_by uuid[] not null default '{}',
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint course_files_offering_version_key unique (offering_id, version)
);
create index course_files_syllabus_version_id_idx on app.course_files (syllabus_version_id);
create index course_files_co_po_matrix_id_idx on app.course_files (co_po_matrix_id);
create index course_files_lesson_plan_id_idx on app.course_files (lesson_plan_id);
create index course_files_created_by_idx on app.course_files (created_by);
create index course_files_last_edited_by_idx on app.course_files (last_edited_by);
create trigger set_updated_at before update on app.course_files
  for each row execute function app.set_updated_at();
create trigger stamp_version_editor before insert or update on app.course_files
  for each row execute function app.stamp_version_editor();

create function app.guard_course_file()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  if current_setting('app.applying_approval', true) = 'on' then
    return new;
  end if;
  if tg_op = 'UPDATE' then
    if old.status not in ('draft', 'changes_requested') then
      raise exception 'this course file version is locked' using errcode = '42501';
    end if;
    if new.offering_id <> old.offering_id or new.version <> old.version then
      raise exception 'a course file cannot move' using errcode = '42501';
    end if;
  end if;
  if new.syllabus_version_id is not null and not exists (
    select 1 from app.syllabus_versions v
     where v.id = new.syllabus_version_id and v.offering_id = new.offering_id and v.status = 'locked'
  ) then
    raise exception 'a course file uses a locked syllabus of its offering' using errcode = '23514';
  end if;
  if new.co_po_matrix_id is not null and not exists (
    select 1 from app.co_po_matrices m
     where m.id = new.co_po_matrix_id and m.offering_id = new.offering_id and m.status = 'confirmed'
       and m.syllabus_version_id is not distinct from new.syllabus_version_id
  ) then
    raise exception 'a course file uses the confirmed CO-PO matrix of its syllabus' using errcode = '23514';
  end if;
  if new.lesson_plan_id is not null and not exists (
    select 1 from app.lesson_plans p
     where p.id = new.lesson_plan_id and p.offering_id = new.offering_id
       and p.status in ('approved', 'released')
       and p.syllabus_version_id is not distinct from new.syllabus_version_id
  ) then
    raise exception 'a course file uses an approved lesson plan of its syllabus' using errcode = '23514';
  end if;
  return new;
end;
$$;
create trigger guard_course_file before insert or update on app.course_files
  for each row execute function app.guard_course_file();

alter table app.course_files enable row level security;
grant select on app.course_files to authenticated, worker_app;
grant insert (id, offering_id, version, syllabus_version_id, co_po_matrix_id, lesson_plan_id, checklist, created_by)
  on app.course_files to authenticated;
grant update (syllabus_version_id, co_po_matrix_id, lesson_plan_id, checklist) on app.course_files to authenticated;
grant delete on app.course_files to authenticated;

create policy course_files_read on app.course_files for select to authenticated
  using (
    app.can_read_offering_content(offering_id)
    or ((select app.has_role('iqac')) and status in ('approved', 'released'))
  );
create policy course_files_insert on app.course_files for insert to authenticated
  with check (
    app.can_write_offering_content(offering_id)
    and created_by = (select app.current_user_id())
    and status = 'draft'
  );
create policy course_files_update on app.course_files for update to authenticated
  using (app.can_write_offering_content(offering_id) and status in ('draft', 'changes_requested'))
  with check (app.can_write_offering_content(offering_id));
create policy course_files_delete on app.course_files for delete to authenticated
  using (app.can_write_offering_content(offering_id) and status = 'draft');
create policy worker_read on app.course_files for select to worker_app using (true);

-- ================================================================ approvals: course files
create or replace function app.entity_state(et app.entity_type, eid uuid) returns app.approval_state
language sql stable security definer set search_path = '' as $$
  select case et
    when 'lesson_plan' then (select l.status from app.lesson_plans l where l.id = eid)
    when 'course_file' then (select f.status from app.course_files f where f.id = eid)
  end;
$$;

create or replace function app.apply_approval()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  current_state app.approval_state;
  current_version integer;
  entity_offering uuid;
  entity_creator uuid;
  entity_editors uuid[];
  entity_last_editor uuid;
  entity_checklist jsonb;
  offering_faculty uuid;
  last_submitter uuid;
begin
  if not app.is_valid_transition(new.from_state, new.to_state) then
    raise exception 'invalid transition % -> %', new.from_state, new.to_state using errcode = '23514';
  end if;

  if new.entity_type = 'lesson_plan' then
    select lp.status, lp.version, lp.offering_id, lp.created_by, lp.edited_by, lp.last_edited_by
      into current_state, current_version, entity_offering, entity_creator, entity_editors, entity_last_editor
      from app.lesson_plans lp
     where lp.id = new.entity_id
       for update;
  elsif new.entity_type = 'course_file' then
    select cf.status, cf.version, cf.offering_id, cf.created_by, cf.edited_by, cf.last_edited_by, cf.checklist
      into current_state, current_version, entity_offering, entity_creator, entity_editors, entity_last_editor,
           entity_checklist
      from app.course_files cf
     where cf.id = new.entity_id
       for update;
  else
    raise exception 'unsupported entity_type %', new.entity_type using errcode = '22023';
  end if;

  if not found then
    raise exception 'entity not found' using errcode = '23503';
  end if;
  if entity_offering <> new.offering_id then
    raise exception 'offering mismatch' using errcode = '23514';
  end if;
  if current_version <> new.entity_version or current_state <> new.from_state then
    raise exception 'stale approval: entity is % v%', current_state, current_version
      using errcode = '40001';
  end if;
  -- Backstop for the server's completeness check: no missing required section.
  if new.entity_type = 'course_file' and new.to_state = 'submitted'
     and coalesce(entity_checklist ->> 'complete', 'false') <> 'true' then
    raise exception 'the course file has missing sections' using errcode = '23514';
  end if;

  if new.to_state in ('approved', 'changes_requested', 'released') then
    select o.faculty_id into offering_faculty
      from app.course_offerings o where o.id = new.offering_id;
    select a.actor_id into last_submitter
      from app.approvals a
     where a.entity_type = new.entity_type and a.entity_id = new.entity_id
       and a.to_state = 'submitted'
     order by a.created_at desc
     limit 1;
    if new.actor_id in (entity_creator, offering_faculty, last_submitter) then
      raise exception 'self-approval is not allowed' using errcode = '42501';
    end if;
    if new.actor_id = entity_last_editor or new.actor_id = any (entity_editors) then
      raise exception 'an editor of this version cannot approve it' using errcode = '42501';
    end if;
  end if;

  perform set_config('app.applying_approval', 'on', true);
  if new.entity_type = 'lesson_plan' then
    update app.lesson_plans set status = new.to_state where id = new.entity_id;
  else
    update app.course_files set status = new.to_state where id = new.entity_id;
  end if;
  perform set_config('app.applying_approval', 'off', true);
  return new;
end;
$$;
revoke execute on function app.apply_approval() from public;

-- ================================================================ render / deliver jobs
-- Queued by the approval itself (same transaction), so an approved entity is always
-- rendered and a released one always delivered; nothing is delivered before release.
-- The queue comes from the transaction setting app.job_queue (the API sets it; tests use
-- their own queues), default 'default'.
create function app.defer_output_job(
  p_task text, p_offering_id uuid, p_entity_type app.entity_type, p_entity_id uuid, p_version integer
)
returns uuid
language plpgsql
security definer
set search_path = procrastinate, pg_catalog
as $$
declare
  q text := coalesce(nullif(current_setting('app.job_queue', true), ''), 'default');
  kind text := replace(p_task, 'viit:', '');
  key text := kind || ':' || p_entity_type || ':' || p_entity_id || ':v' || p_version;
  ex uuid;
  job bigint;
begin
  if p_task not in ('viit:render_output', 'viit:deliver_output') then
    raise exception 'unknown task %', p_task using errcode = '22023';
  end if;
  if q !~ '^[a-z0-9_]{1,63}$' then
    raise exception 'invalid queue name' using errcode = '22023';
  end if;
  select w.id into ex from ops.workflow_executions w where w.idempotency_key = key;
  if found then
    return ex;
  end if;
  ex := gen_random_uuid();
  insert into ops.workflow_executions
    (id, graph, status, requested_by, offering_id, idempotency_key, thread_id)
  values (ex, kind, 'queued', app.current_user_id(), p_offering_id, key, ex::text);
  -- lock: one output job per entity at a time; queueing lock: one queued job per key.
  select (procrastinate_defer_jobs_v2(array[
    row(q, p_task, 0, 'output:' || p_entity_id, key,
        jsonb_build_object('entity_type', p_entity_type, 'entity_id', p_entity_id,
                           'entity_version', p_version, 'execution_id', ex),
        null, null)::procrastinate_job_to_defer_v2
  ]))[1] into job;
  update ops.workflow_executions set job_id = job where id = ex;
  return ex;
end;
$$;
revoke execute on function app.defer_output_job(text, uuid, app.entity_type, uuid, integer) from public;

create function app.enqueue_output_jobs()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  if new.to_state = 'approved' then
    perform app.defer_output_job('viit:render_output', new.offering_id, new.entity_type,
                                 new.entity_id, new.entity_version);
  elsif new.to_state = 'released' then
    perform app.defer_output_job('viit:deliver_output', new.offering_id, new.entity_type,
                                 new.entity_id, new.entity_version);
  end if;
  return null;
end;
$$;
revoke execute on function app.enqueue_output_jobs() from public;
create trigger enqueue_output_jobs after insert on app.approvals
  for each row execute function app.enqueue_output_jobs();

-- Jobs: the requester (HoD who approved/released) and the HoD of the department can read
-- them already (app.can_read_job). The owner faculty sees the outputs, not the job.
