-- Phase 2: core reference and identity tables in the `app` schema.
-- Grants and RLS policies are in later migrations of this phase.

-- ---------------------------------------------------------------- types
create type app.user_role as enum ('faculty', 'hod', 'iqac', 'admin');
create type app.day_type as enum ('working', 'holiday', 'exam');
create type app.syllabus_status as enum ('draft', 'confirmed', 'locked');
create type app.approval_state as enum ('draft', 'submitted', 'changes_requested', 'approved', 'released');
create type app.co_po_source as enum ('ai', 'faculty');
create type app.parse_status as enum ('pending', 'parsing', 'parsed', 'failed');
-- Entities that go through the approval state machine. Course files and
-- question papers are added with their modules (alter type ... add value).
create type app.entity_type as enum ('lesson_plan');

-- ---------------------------------------------------------------- helpers
create function app.set_updated_at()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  new.updated_at := now();
  return new;
end;
$$;

-- ---------------------------------------------------------------- organisation
create table app.departments (
  id uuid primary key default gen_random_uuid(),
  code text not null unique,
  name text not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create table app.programs (
  id uuid primary key default gen_random_uuid(),
  department_id uuid not null references app.departments (id) on delete restrict,
  code text not null unique,
  name text not null,
  degree text not null,  -- e.g. 'B.Tech'. TODO(VIIT): confirm programme list
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index programs_department_id_idx on app.programs (department_id);

create table app.regulations (
  id uuid primary key default gen_random_uuid(),
  code text not null unique,  -- e.g. 'R23'. TODO(VIIT): confirm regulation codes
  name text not null,
  effective_from_year smallint check (effective_from_year between 2000 and 2100),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

-- ---------------------------------------------------------------- people
create table app.profiles (
  id uuid primary key references auth.users (id) on delete cascade,
  email text not null,
  full_name text not null default '',
  active boolean not null default true,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create unique index profiles_email_key on app.profiles (lower(email));

create table app.user_roles (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references app.profiles (id) on delete cascade,
  role app.user_role not null,
  department_id uuid references app.departments (id) on delete cascade,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  -- faculty and hod always belong to a department; admin and iqac may be institution-wide
  constraint user_roles_department_required
    check (role in ('admin', 'iqac') or department_id is not null),
  constraint user_roles_unique unique nulls not distinct (user_id, role, department_id)
);
create index user_roles_user_id_idx on app.user_roles (user_id);
create index user_roles_department_id_idx on app.user_roles (department_id);

-- A profile row for every Supabase Auth user.
create function app.handle_new_auth_user()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  insert into app.profiles (id, email, full_name)
  values (new.id, new.email, coalesce(new.raw_user_meta_data ->> 'full_name', ''))
  on conflict (id) do nothing;
  return new;
end;
$$;
revoke execute on function app.handle_new_auth_user() from public;

create trigger on_auth_user_created
  after insert on auth.users
  for each row execute function app.handle_new_auth_user();

-- ---------------------------------------------------------------- calendars
create table app.academic_calendars (
  id uuid primary key default gen_random_uuid(),
  name text not null,
  academic_year text not null check (academic_year ~ '^\d{4}-\d{2}$'),  -- e.g. '2026-27'
  -- TODO(VIIT): semester numbering (1-8 vs odd/even term)
  semester smallint not null check (semester between 1 and 8),
  department_id uuid references app.departments (id) on delete cascade,  -- null = institution-wide
  start_date date not null,
  end_date date not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint academic_calendars_dates check (end_date >= start_date)
);
create index academic_calendars_department_id_idx on app.academic_calendars (department_id);

create table app.calendar_days (
  calendar_id uuid not null references app.academic_calendars (id) on delete cascade,
  date date not null,
  day_type app.day_type not null,
  periods smallint not null default 0 check (periods between 0 and 12),  -- TODO(VIIT): periods per day
  note text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  primary key (calendar_id, date)
);

-- ---------------------------------------------------------------- courses
create table app.courses (
  id uuid primary key default gen_random_uuid(),
  department_id uuid not null references app.departments (id) on delete restrict,
  program_id uuid references app.programs (id) on delete restrict,
  regulation_id uuid not null references app.regulations (id) on delete restrict,
  code text not null,
  title text not null,
  credits numeric(3, 1) check (credits >= 0),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint courses_regulation_code_key unique (regulation_id, code)
);
create index courses_department_id_idx on app.courses (department_id);
create index courses_program_id_idx on app.courses (program_id);

create table app.course_offerings (
  id uuid primary key default gen_random_uuid(),
  course_id uuid not null references app.courses (id) on delete restrict,
  academic_year text not null check (academic_year ~ '^\d{4}-\d{2}$'),
  semester smallint not null check (semester between 1 and 8),
  section text not null,
  faculty_id uuid references app.profiles (id) on delete restrict,
  calendar_id uuid references app.academic_calendars (id) on delete restrict,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint course_offerings_key unique (course_id, academic_year, semester, section)
);
create index course_offerings_faculty_id_idx on app.course_offerings (faculty_id);
create index course_offerings_calendar_id_idx on app.course_offerings (calendar_id);
