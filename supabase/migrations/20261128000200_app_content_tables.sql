-- Phase 2: course content, documents, outputs and the approval state machine.
-- Every content row hangs off a course offering (directly or via its parent),
-- which is what the RLS policies key on.

-- ---------------------------------------------------------------- source documents
create table app.source_documents (
  id uuid primary key default gen_random_uuid(),
  offering_id uuid not null references app.course_offerings (id) on delete cascade,
  storage_path text not null unique,
  sha256 text not null check (sha256 ~ '^[0-9a-f]{64}$'),
  mime text not null,
  size_bytes bigint check (size_bytes >= 0),
  parse_status app.parse_status not null default 'pending',
  uploaded_by uuid references app.profiles (id) on delete set null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint source_documents_offering_sha256_key unique (offering_id, sha256)
);
create index source_documents_uploaded_by_idx on app.source_documents (uploaded_by);

-- ---------------------------------------------------------------- syllabus
-- TODO(VIIT): a syllabus is per course+regulation; it is kept per offering for now so
-- each faculty member confirms their own copy. Revisit if sections must share one.
create table app.syllabus_versions (
  id uuid primary key default gen_random_uuid(),
  offering_id uuid not null references app.course_offerings (id) on delete cascade,
  version integer not null default 1 check (version > 0),
  status app.syllabus_status not null default 'draft',
  source_document_id uuid references app.source_documents (id) on delete set null,
  created_by uuid references app.profiles (id) on delete set null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint syllabus_versions_offering_version_key unique (offering_id, version)
);
create index syllabus_versions_source_document_id_idx on app.syllabus_versions (source_document_id);
create index syllabus_versions_created_by_idx on app.syllabus_versions (created_by);

create table app.units (
  id uuid primary key default gen_random_uuid(),
  syllabus_version_id uuid not null references app.syllabus_versions (id) on delete cascade,
  number smallint not null check (number > 0),
  title text not null,
  planned_hours numeric(5, 1) check (planned_hours >= 0),
  position smallint not null default 0,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint units_syllabus_number_key unique (syllabus_version_id, number)
);

create table app.topics (
  id uuid primary key default gen_random_uuid(),
  unit_id uuid not null references app.units (id) on delete cascade,
  title text not null,
  planned_hours numeric(4, 1) check (planned_hours >= 0),
  position smallint not null default 0,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index topics_unit_id_position_idx on app.topics (unit_id, position);

create table app.course_outcomes (
  id uuid primary key default gen_random_uuid(),
  syllabus_version_id uuid not null references app.syllabus_versions (id) on delete cascade,
  code text not null,  -- e.g. 'CO1'
  statement text not null,
  position smallint not null default 0,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint course_outcomes_syllabus_code_key unique (syllabus_version_id, code)
);

-- Programme outcomes and programme-specific outcomes. TODO(VIIT): PO/PSO lists per programme.
create table app.program_outcomes (
  id uuid primary key default gen_random_uuid(),
  program_id uuid not null references app.programs (id) on delete cascade,
  code text not null,  -- e.g. 'PO1'
  statement text not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint program_outcomes_program_code_key unique (program_id, code)
);

create table app.pso (
  id uuid primary key default gen_random_uuid(),
  program_id uuid not null references app.programs (id) on delete cascade,
  code text not null,  -- e.g. 'PSO1'
  statement text not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint pso_program_code_key unique (program_id, code)
);

create table app.co_po_mappings (
  id uuid primary key default gen_random_uuid(),
  course_outcome_id uuid not null references app.course_outcomes (id) on delete cascade,
  program_outcome_id uuid references app.program_outcomes (id) on delete cascade,
  pso_id uuid references app.pso (id) on delete cascade,
  level smallint not null check (level between 0 and 3),  -- TODO(VIIT): confirm 0-3 scale
  justification text,
  set_by app.co_po_source not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint co_po_mappings_one_target check (num_nonnulls(program_outcome_id, pso_id) = 1),
  constraint co_po_mappings_key unique nulls not distinct (course_outcome_id, program_outcome_id, pso_id)
);
create index co_po_mappings_program_outcome_id_idx on app.co_po_mappings (program_outcome_id);
create index co_po_mappings_pso_id_idx on app.co_po_mappings (pso_id);

-- ---------------------------------------------------------------- lesson plans
create table app.lesson_plans (
  id uuid primary key default gen_random_uuid(),
  offering_id uuid not null references app.course_offerings (id) on delete cascade,
  syllabus_version_id uuid not null references app.syllabus_versions (id) on delete restrict,
  version integer not null default 1 check (version > 0),
  -- Changed only by inserting into app.approvals (see app.apply_approval()).
  status app.approval_state not null default 'draft',
  created_by uuid references app.profiles (id) on delete set null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint lesson_plans_offering_version_key unique (offering_id, version)
);
create index lesson_plans_syllabus_version_id_idx on app.lesson_plans (syllabus_version_id);
create index lesson_plans_created_by_idx on app.lesson_plans (created_by);

create table app.lesson_sessions (
  id uuid primary key default gen_random_uuid(),
  lesson_plan_id uuid not null references app.lesson_plans (id) on delete cascade,
  session_no integer not null check (session_no > 0),
  planned_date date,
  period smallint check (period between 1 and 12),
  unit_id uuid references app.units (id) on delete set null,
  topic_id uuid references app.topics (id) on delete set null,
  title text not null default '',
  notes text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint lesson_sessions_plan_session_key unique (lesson_plan_id, session_no)
);
create index lesson_sessions_unit_id_idx on app.lesson_sessions (unit_id);
create index lesson_sessions_topic_id_idx on app.lesson_sessions (topic_id);

-- ---------------------------------------------------------------- templates and outputs
create table app.templates (
  id uuid primary key default gen_random_uuid(),
  name text not null,      -- matches packages/documents/templates/<name>
  version text not null,   -- e.g. 'v1'
  storage_path text not null,
  active boolean not null default false,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint templates_name_version_key unique (name, version)
);
create unique index templates_one_active_per_name on app.templates (name) where active;

create table app.output_versions (
  id uuid primary key default gen_random_uuid(),
  offering_id uuid not null references app.course_offerings (id) on delete cascade,
  entity_type app.entity_type not null,
  entity_id uuid not null,
  version integer not null check (version > 0),
  template_id uuid not null references app.templates (id) on delete restrict,
  docx_path text,
  pdf_path text,
  sha256 text check (sha256 ~ '^[0-9a-f]{64}$'),
  created_by uuid references app.profiles (id) on delete set null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint output_versions_entity_version_key unique (entity_type, entity_id, version)
);
create index output_versions_offering_id_idx on app.output_versions (offering_id);
create index output_versions_template_id_idx on app.output_versions (template_id);

-- ---------------------------------------------------------------- approvals (append-only history)
create function app.is_valid_transition(from_state app.approval_state, to_state app.approval_state)
returns boolean
language sql
immutable
set search_path = ''
as $$
  select (from_state, to_state) in (
    ('draft'::app.approval_state, 'submitted'::app.approval_state),
    ('submitted', 'changes_requested'),
    ('submitted', 'approved'),
    ('changes_requested', 'submitted'),
    ('approved', 'released')
  );
$$;

create table app.approvals (
  id uuid primary key default gen_random_uuid(),
  offering_id uuid not null references app.course_offerings (id) on delete cascade,
  entity_type app.entity_type not null,
  entity_id uuid not null,
  entity_version integer not null,
  from_state app.approval_state not null,
  to_state app.approval_state not null,
  actor_id uuid not null references app.profiles (id) on delete restrict,
  comment text,
  created_at timestamptz not null default now(),
  constraint approvals_valid_transition check (app.is_valid_transition(from_state, to_state))
);
create index approvals_entity_idx on app.approvals (entity_type, entity_id, created_at);
create index approvals_offering_id_idx on app.approvals (offering_id);
create index approvals_actor_id_idx on app.approvals (actor_id);

-- Applies an approval row to its entity: checks the current state and version,
-- blocks self-approval, then moves the entity to the new state.
create function app.apply_approval()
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
  offering_faculty uuid;
  last_submitter uuid;
begin
  if not app.is_valid_transition(new.from_state, new.to_state) then
    raise exception 'invalid transition % -> %', new.from_state, new.to_state using errcode = '23514';
  end if;

  if new.entity_type = 'lesson_plan' then
    select lp.status, lp.version, lp.offering_id, lp.created_by
      into current_state, current_version, entity_offering, entity_creator
      from app.lesson_plans lp
     where lp.id = new.entity_id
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
  end if;

  if new.entity_type = 'lesson_plan' then
    update app.lesson_plans set status = new.to_state where id = new.entity_id;
  end if;
  return new;
end;
$$;
revoke execute on function app.apply_approval() from public;

create trigger approvals_apply
  before insert on app.approvals
  for each row execute function app.apply_approval();

create function app.forbid_mutation()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  raise exception '%.% is append-only', tg_table_schema, tg_table_name using errcode = '42501';
end;
$$;

create trigger approvals_append_only
  before update or delete on app.approvals
  for each row execute function app.forbid_mutation();
create trigger approvals_no_truncate
  before truncate on app.approvals
  for each statement execute function app.forbid_mutation();

-- ---------------------------------------------------------------- updated_at triggers
do $$
declare
  t record;
begin
  for t in
    select c.table_name
      from information_schema.columns c
      join information_schema.tables tb
        on tb.table_schema = c.table_schema and tb.table_name = c.table_name
     where c.table_schema = 'app' and c.column_name = 'updated_at' and tb.table_type = 'BASE TABLE'
  loop
    execute format(
      'create trigger set_updated_at before update on app.%I for each row execute function app.set_updated_at()',
      t.table_name
    );
  end loop;
end;
$$;
