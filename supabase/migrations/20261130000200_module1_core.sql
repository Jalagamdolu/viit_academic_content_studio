-- Phase 4: Module 1 core: timetable, CO-PO matrix, lesson plan sessions.

create type app.slot_kind as enum ('theory', 'lab');
create type app.matrix_status as enum ('draft', 'confirmed');

-- ================================================================ calendar: last instruction day
alter table app.academic_calendars
  add column last_instruction_date date,
  add constraint academic_calendars_last_instruction
    check (last_instruction_date is null or last_instruction_date between start_date and end_date);

-- ================================================================ offering timetable
-- One row per weekly slot. TODO(VIIT) #3: where the real timetable comes from.
create table app.offering_timetable_slots (
  id uuid primary key default gen_random_uuid(),
  offering_id uuid not null references app.course_offerings (id) on delete cascade,
  weekday smallint not null check (weekday between 1 and 7),       -- ISO: 1 = Monday
  start_period smallint not null check (start_period between 1 and 12),
  periods smallint not null default 1 check (periods between 1 and 6), -- length of the slot
  kind app.slot_kind not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint offering_timetable_slots_key unique (offering_id, weekday, start_period)
);
create trigger set_updated_at before update on app.offering_timetable_slots
  for each row execute function app.set_updated_at();

-- ================================================================ CO-PO matrix (one per locked syllabus version)
create table app.co_po_matrices (
  id uuid primary key default gen_random_uuid(),
  offering_id uuid not null references app.course_offerings (id) on delete cascade,
  syllabus_version_id uuid not null unique references app.syllabus_versions (id) on delete restrict,
  status app.matrix_status not null default 'draft',
  averaging_method text not null default 'mean_nonzero',
  averages jsonb,                     -- {"PO1": 2.33, ...}: computed by viit_rules.co_po on confirm
  llm_call_id bigint references ops.llm_calls (id) on delete set null,
  workflow_execution_id uuid unique references ops.workflow_executions (id) on delete set null,
  created_by uuid references app.profiles (id) on delete set null,
  last_edited_by uuid references app.profiles (id) on delete set null,
  edited_by uuid[] not null default '{}',
  confirmed_at timestamptz,
  confirmed_by uuid references app.profiles (id) on delete set null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index co_po_matrices_offering_id_idx on app.co_po_matrices (offering_id);
create index co_po_matrices_llm_call_id_idx on app.co_po_matrices (llm_call_id);
create trigger set_updated_at before update on app.co_po_matrices
  for each row execute function app.set_updated_at();
create trigger stamp_version_editor before insert or update on app.co_po_matrices
  for each row execute function app.stamp_version_editor();

create function app.co_po_matrix_status_of_syllabus(sv uuid) returns app.matrix_status
language sql stable security definer set search_path = '' as $$
  select m.status from app.co_po_matrices m where m.syllabus_version_id = sv;
$$;
revoke execute on function app.co_po_matrix_status_of_syllabus(uuid) from public;
grant execute on function app.co_po_matrix_status_of_syllabus(uuid) to authenticated, worker_app;

-- A matrix needs a locked syllabus of the same offering; a confirmed matrix is immutable.
-- Confirming a matrix never touches (or unlocks) the syllabus (answers open question #23).
create function app.guard_co_po_matrix()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  if tg_op = 'INSERT' then
    if app.syllabus_status_of(new.syllabus_version_id) is distinct from 'locked'
       or app.syllabus_offering_id(new.syllabus_version_id) <> new.offering_id then
      raise exception 'a CO-PO matrix needs a locked syllabus of the same offering' using errcode = '23514';
    end if;
    return new;
  end if;
  if old.status = 'confirmed' then
    raise exception 'this CO-PO matrix is confirmed' using errcode = '42501';
  end if;
  if tg_op = 'DELETE' then
    return old;
  end if;
  if new.syllabus_version_id <> old.syllabus_version_id or new.offering_id <> old.offering_id then
    raise exception 'a matrix cannot move to another syllabus' using errcode = '42501';
  end if;
  if new.status = 'confirmed' and new.averages is null then
    raise exception 'confirming a matrix requires computed averages' using errcode = '23514';
  end if;
  return new;
end;
$$;
create trigger guard_co_po_matrix before insert or update or delete on app.co_po_matrices
  for each row execute function app.guard_co_po_matrix();

-- Mappings are editable while their matrix is a draft (no longer tied to the syllabus status).
create function app.guard_co_po_mapping()
returns trigger
language plpgsql
set search_path = ''
as $$
declare
  co uuid;
begin
  if tg_op = 'DELETE' then co := old.course_outcome_id; else co := new.course_outcome_id; end if;
  if app.co_po_matrix_status_of_syllabus(app.course_outcome_syllabus_version_id(co)) is distinct from 'draft' then
    raise exception 'CO-PO mappings can only change while their matrix is a draft' using errcode = '42501';
  end if;
  if tg_op = 'DELETE' then return old; end if;
  return new;
end;
$$;
create trigger guard_co_po_mapping before insert or update or delete on app.co_po_mappings
  for each row execute function app.guard_co_po_mapping();

-- Mapping edits mark the matrix (not the locked syllabus) as edited.
drop trigger note_syllabus_editor on app.co_po_mappings;
create function app.note_co_po_editor()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  uid uuid := app.current_user_id();
  sv uuid;
begin
  if uid is null then
    return null;
  end if;
  if tg_op = 'DELETE' then sv := app.course_outcome_syllabus_version_id(old.course_outcome_id);
  else sv := app.course_outcome_syllabus_version_id(new.course_outcome_id); end if;
  update app.co_po_matrices
     set edited_by = edited_by || uid, last_edited_by = uid
   where syllabus_version_id = sv and status = 'draft' and not (uid = any (edited_by));
  return null;
end;
$$;
revoke execute on function app.note_co_po_editor() from public;
create trigger note_co_po_editor after insert or update or delete on app.co_po_mappings
  for each row execute function app.note_co_po_editor();

alter policy co_po_mappings_insert on app.co_po_mappings
  with check (
    app.can_write_offering_content(app.syllabus_offering_id(app.course_outcome_syllabus_version_id(course_outcome_id)))
    and app.co_po_matrix_status_of_syllabus(app.course_outcome_syllabus_version_id(course_outcome_id)) = 'draft'
  );
alter policy co_po_mappings_update on app.co_po_mappings
  using (
    app.can_write_offering_content(app.syllabus_offering_id(app.course_outcome_syllabus_version_id(course_outcome_id)))
    and app.co_po_matrix_status_of_syllabus(app.course_outcome_syllabus_version_id(course_outcome_id)) = 'draft'
  )
  with check (
    app.can_write_offering_content(app.syllabus_offering_id(app.course_outcome_syllabus_version_id(course_outcome_id)))
    and app.co_po_matrix_status_of_syllabus(app.course_outcome_syllabus_version_id(course_outcome_id)) = 'draft'
  );
alter policy co_po_mappings_delete on app.co_po_mappings
  using (
    app.can_write_offering_content(app.syllabus_offering_id(app.course_outcome_syllabus_version_id(course_outcome_id)))
    and app.co_po_matrix_status_of_syllabus(app.course_outcome_syllabus_version_id(course_outcome_id)) = 'draft'
  );
alter policy worker_insert on app.co_po_mappings
  with check (
    set_by = 'ai'
    and app.co_po_matrix_status_of_syllabus(app.course_outcome_syllabus_version_id(course_outcome_id)) = 'draft'
  );
alter policy worker_update on app.co_po_mappings
  using (
    set_by = 'ai'
    and app.co_po_matrix_status_of_syllabus(app.course_outcome_syllabus_version_id(course_outcome_id)) = 'draft'
  )
  with check (set_by = 'ai');
alter policy worker_delete on app.co_po_mappings
  using (
    set_by = 'ai'
    and app.co_po_matrix_status_of_syllabus(app.course_outcome_syllabus_version_id(course_outcome_id)) = 'draft'
  );

-- ================================================================ lesson plans and sessions
alter table app.lesson_plans
  add column co_po_matrix_id uuid references app.co_po_matrices (id) on delete restrict,
  add column allocation jsonb,         -- viit_rules.allocation summary + slots (dates are fixed by it)
  add column validation_report jsonb,  -- viit_rules.lesson_plan report
  add column workflow_execution_id uuid unique references ops.workflow_executions (id) on delete set null;
create index lesson_plans_co_po_matrix_id_idx on app.lesson_plans (co_po_matrix_id);

alter table app.lesson_sessions
  drop column topic_id,
  add column weekday smallint check (weekday between 1 and 7),
  add column slot_kind app.slot_kind not null default 'theory',
  add column periods smallint not null default 1 check (periods between 1 and 12),
  add column topic_ids uuid[] not null default '{}',
  add column objective text,
  add column method text,
  add column co_codes text[] not null default '{}',
  add column activity text,
  add column book_references text[] not null default '{}',
  add column is_buffer boolean not null default false;

-- Sessions are created by the worker from the allocation. Users may edit the content
-- columns only: dates, slots, units and topic assignment are fixed by the allocation.
revoke insert, update, delete on app.lesson_sessions from authenticated;
grant update (title, notes, objective, method, co_codes, activity, book_references)
  on app.lesson_sessions to authenticated;
-- Plans are created by the worker; users may delete a draft and the API stores the report.
revoke insert on app.lesson_plans from authenticated;
revoke update (syllabus_version_id) on app.lesson_plans from authenticated;
grant update (validation_report) on app.lesson_plans to authenticated;
grant update (allocation, validation_report) on app.lesson_plans to worker_app;

-- ================================================================ grants and RLS for the new tables
grant select on app.offering_timetable_slots, app.co_po_matrices to authenticated, worker_app;
grant insert, update, delete on app.offering_timetable_slots to authenticated;
grant insert on app.co_po_matrices to authenticated;
grant update (status, averaging_method, averages, confirmed_at, confirmed_by, workflow_execution_id)
  on app.co_po_matrices to authenticated;
grant update (llm_call_id) on app.co_po_matrices to worker_app;

alter table app.offering_timetable_slots enable row level security;
alter table app.co_po_matrices enable row level security;

-- Timetable: visible with the offering; managed like offerings (admin, HoD of the department).
create policy timetable_read on app.offering_timetable_slots for select to authenticated
  using (exists (select 1 from app.course_offerings o where o.id = offering_id));
create policy timetable_insert on app.offering_timetable_slots for insert to authenticated
  with check ((select app.has_role('admin')) or app.is_hod_of(app.offering_department_id(offering_id)));
create policy timetable_update on app.offering_timetable_slots for update to authenticated
  using ((select app.has_role('admin')) or app.is_hod_of(app.offering_department_id(offering_id)))
  with check ((select app.has_role('admin')) or app.is_hod_of(app.offering_department_id(offering_id)));
create policy timetable_delete on app.offering_timetable_slots for delete to authenticated
  using ((select app.has_role('admin')) or app.is_hod_of(app.offering_department_id(offering_id)));
create policy worker_read on app.offering_timetable_slots for select to worker_app using (true);

-- CO-PO matrix: owner faculty writes; HoD reads; IQAC reads confirmed.
create policy co_po_matrices_read on app.co_po_matrices for select to authenticated
  using (
    app.can_read_offering_content(offering_id)
    or ((select app.has_role('iqac')) and status = 'confirmed')
  );
create policy co_po_matrices_insert on app.co_po_matrices for insert to authenticated
  with check (app.can_write_offering_content(offering_id) and status = 'draft');
create policy co_po_matrices_update on app.co_po_matrices for update to authenticated
  using (app.can_write_offering_content(offering_id) and status = 'draft')
  with check (app.can_write_offering_content(offering_id));
create policy worker_read on app.co_po_matrices for select to worker_app using (true);
create policy worker_update on app.co_po_matrices for update to worker_app
  using (status = 'draft') with check (status = 'draft');
