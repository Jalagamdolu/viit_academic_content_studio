-- Module 3: lecture material from the course's own PDFs (RAG over pgvector).
--   material_sources: an uploaded course PDF (app.source_documents) and its ingest status
--   material_chunks: text chunks + Gemini embeddings (worker only; users never query them)
--   lecture_materials: notes + slide outline + quiz, cited to chunks; approval like Module 1
-- Approved -> render (DOCX/PDF); released -> Drive + Google Form quiz + link-only email.
-- IQAC has no access (the proposal limits IQAC to approved course files).
create extension if not exists vector with schema extensions;
grant usage on schema extensions to worker_app;

create table app.material_sources (
  id uuid primary key default gen_random_uuid(),
  offering_id uuid not null references app.course_offerings (id) on delete cascade,
  source_document_id uuid not null unique references app.source_documents (id) on delete cascade,
  title text not null check (length(title) between 1 and 300),
  status text not null default 'pending' check (status in ('pending', 'ready', 'no_text', 'failed')),
  pages integer,
  chunks integer,
  error_code text,
  created_by uuid references app.profiles (id) on delete set null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index material_sources_offering_idx on app.material_sources (offering_id);
create index material_sources_created_by_idx on app.material_sources (created_by);
create trigger set_updated_at before update on app.material_sources
  for each row execute function app.set_updated_at();

create table app.material_chunks (
  id bigint generated always as identity primary key,
  source_id uuid not null references app.material_sources (id) on delete cascade,
  offering_id uuid not null references app.course_offerings (id) on delete cascade,
  position integer not null,
  page integer,
  text text not null check (length(text) between 1 and 4000),
  embedding extensions.vector(768) not null,
  created_at timestamptz not null default now(),
  constraint material_chunks_position_key unique (source_id, position)
);
create index material_chunks_offering_idx on app.material_chunks (offering_id);
create index material_chunks_embedding_idx on app.material_chunks
  using hnsw (embedding extensions.vector_cosine_ops);

create table app.lecture_materials (
  id uuid primary key default gen_random_uuid(),
  offering_id uuid not null references app.course_offerings (id) on delete cascade,
  syllabus_version_id uuid not null references app.syllabus_versions (id) on delete restrict,
  unit_id uuid references app.units (id) on delete set null,
  topic text not null check (length(topic) between 1 and 300),
  version integer not null default 1 check (version > 0),
  status app.approval_state not null default 'draft',  -- changed only by app.approvals
  content jsonb not null,  -- viit_schemas.materials.MaterialContent
  sources jsonb not null default '[]',  -- [{key, chunk_id, source_title, page, excerpt}]
  validation_report jsonb,
  workflow_execution_id uuid unique references ops.workflow_executions (id) on delete set null,
  llm_call_id bigint references ops.llm_calls (id) on delete set null,
  created_by uuid references app.profiles (id) on delete set null,
  last_edited_by uuid references app.profiles (id) on delete set null,
  edited_by uuid[] not null default '{}',
  form_id text,
  form_link text,
  delivered_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint lecture_materials_offering_version_key unique (offering_id, version)
);
create index lecture_materials_syllabus_idx on app.lecture_materials (syllabus_version_id);
create index lecture_materials_unit_idx on app.lecture_materials (unit_id);
create index lecture_materials_llm_call_idx on app.lecture_materials (llm_call_id);
create index lecture_materials_created_by_idx on app.lecture_materials (created_by);
create index lecture_materials_last_edited_by_idx on app.lecture_materials (last_edited_by);
create trigger set_updated_at before update on app.lecture_materials
  for each row execute function app.set_updated_at();
create trigger stamp_version_editor before insert or update on app.lecture_materials
  for each row execute function app.stamp_version_editor();

alter table app.material_sources enable row level security;
alter table app.material_chunks enable row level security;
alter table app.lecture_materials enable row level security;

-- users (via the API): owner adds sources and edits drafts; owner + HoD read. No IQAC.
grant select on app.material_sources, app.lecture_materials to authenticated;
grant insert (offering_id, source_document_id, title, created_by) on app.material_sources to authenticated;
grant update (content, validation_report) on app.lecture_materials to authenticated;
create policy material_sources_read on app.material_sources for select to authenticated
  using (app.can_read_offering_content(offering_id));
create policy material_sources_insert on app.material_sources for insert to authenticated
  with check (app.can_write_offering_content(offering_id) and created_by = (select app.current_user_id()));
create policy lecture_materials_read on app.lecture_materials for select to authenticated
  using (app.can_read_offering_content(offering_id));
create policy lecture_materials_update on app.lecture_materials for update to authenticated
  using (app.can_write_offering_content(offering_id) and status in ('draft', 'changes_requested'))
  with check (app.can_write_offering_content(offering_id));

-- worker: ingest, draft, record delivery after release
grant select on app.material_sources, app.material_chunks, app.lecture_materials to worker_app;
grant update (status, pages, chunks, error_code) on app.material_sources to worker_app;
grant insert, delete on app.material_chunks to worker_app;
grant insert on app.lecture_materials to worker_app;
grant update (validation_report, form_id, form_link, delivered_at) on app.lecture_materials to worker_app;
create policy worker_read on app.material_sources for select to worker_app using (true);
create policy worker_update on app.material_sources for update to worker_app using (true) with check (true);
create policy worker_read on app.material_chunks for select to worker_app using (true);
create policy worker_insert on app.material_chunks for insert to worker_app with check (true);
create policy worker_delete on app.material_chunks for delete to worker_app using (true);
create policy worker_read on app.lecture_materials for select to worker_app using (true);
create policy worker_insert on app.lecture_materials for insert to worker_app with check (true);
create policy worker_deliver on app.lecture_materials for update to worker_app
  using (status = 'released') with check (status = 'released');

-- the built-in placeholder template (TODO(VIIT) #45: VIIT's lecture notes format)
alter table app.templates drop constraint templates_type_check;
alter table app.templates
  add constraint templates_type_check check (name in ('lesson_plan', 'course_file', 'lecture_material'));
insert into app.templates (id, name, version, storage_path, active, lint_passed, activated_at)
values ('7e000000-0000-4000-8000-000000000003', 'lecture_material', 'v1',
        'repo:lecture_material/v1/template.docx', true, true, now())
on conflict (id) do nothing;

-- ================================================================ approvals
create or replace function app.entity_state(et app.entity_type, eid uuid) returns app.approval_state
language sql stable security definer set search_path = '' as $$
  select case et
    when 'lesson_plan' then (select l.status from app.lesson_plans l where l.id = eid)
    when 'course_file' then (select f.status from app.course_files f where f.id = eid)
    when 'resource_list' then (select r.status from app.resource_lists r where r.id = eid)
    when 'question_paper' then (select q.status from exam.question_papers q where q.id = eid)
    when 'lecture_material' then (select m.status from app.lecture_materials m where m.id = eid)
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
  elsif new.entity_type = 'resource_list' then
    select rl.status, rl.version, rl.offering_id, rl.created_by, rl.edited_by, rl.last_edited_by,
           rl.validation_report
      into current_state, current_version, entity_offering, entity_creator, entity_editors, entity_last_editor,
           entity_checklist
      from app.resource_lists rl
     where rl.id = new.entity_id
       for update;
  elsif new.entity_type = 'question_paper' then
    select qp.status, qp.version, qp.offering_id, qp.created_by, qp.edited_by, qp.last_edited_by,
           qp.validation_report
      into current_state, current_version, entity_offering, entity_creator, entity_editors, entity_last_editor,
           entity_checklist
      from exam.question_papers qp
     where qp.id = new.entity_id
       for update;
  elsif new.entity_type = 'lecture_material' then
    select lm.status, lm.version, lm.offering_id, lm.created_by, lm.edited_by, lm.last_edited_by,
           lm.validation_report
      into current_state, current_version, entity_offering, entity_creator, entity_editors, entity_last_editor,
           entity_checklist
      from app.lecture_materials lm
     where lm.id = new.entity_id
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
  -- Backstop for the server's rules: the stored report must have passed.
  if new.entity_type in ('resource_list', 'question_paper', 'lecture_material')
     and new.to_state = 'submitted'
     and coalesce(entity_checklist ->> 'passed', 'false') <> 'true' then
    raise exception 'the % does not pass the rules', replace(new.entity_type::text, '_', ' ')
      using errcode = '23514';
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
  elsif new.entity_type = 'course_file' then
    update app.course_files set status = new.to_state where id = new.entity_id;
  elsif new.entity_type = 'question_paper' then
    update exam.question_papers set status = new.to_state where id = new.entity_id;
  elsif new.entity_type = 'lecture_material' then
    update app.lecture_materials set status = new.to_state where id = new.entity_id;
  else
    update app.resource_lists set status = new.to_state where id = new.entity_id;
    if new.to_state = 'approved' then
      -- what documents and the Sheet show: our own title, confirmed at approval
      update app.resource_items
         set confirmed_title = coalesce(confirmed_title, left(source_title, 300), url)
       where resource_list_id = new.entity_id and not removed;
    end if;
  end if;
  perform set_config('app.applying_approval', 'off', true);
  return new;
end;
$$;
revoke execute on function app.apply_approval() from public;
