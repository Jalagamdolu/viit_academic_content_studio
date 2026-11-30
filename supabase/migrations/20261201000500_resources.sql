-- Module 4, commit 1: storage for the course resource curator (no AI yet).
--   app.resource_catalogue : admin-maintained trusted links (NPTEL/OCW/OpenStax course pages...)
--   app.resource_lists     : one versioned list per offering + syllabus (approval in commit 3)
--   app.resource_items     : one row per resource; URL from a provider/catalogue/faculty,
--                            never from a model; link status from the guarded link checker.
-- YouTube API data (source_* columns) is provider metadata: refreshed within 30 days and
-- deleted when the video is gone or private. What documents and the Sheet show is our own
-- data: url + confirmed_title (copied in by faculty at approval).

create type app.resource_type as enum ('video', 'book', 'notes', 'article', 'paper', 'course');
create type app.link_status as enum
  ('unchecked', 'ok', 'broken', 'blocked', 'unreachable', 'robots_disallowed', 'gone');

-- ================================================================ catalogue (admin)
create table app.resource_catalogue (
  id uuid primary key default gen_random_uuid(),
  title text not null check (length(title) between 1 and 300),
  url text not null unique check (url ~ '^https?://' and length(url) <= 2000),
  publisher text not null default '',  -- e.g. NPTEL, MIT OCW, OpenStax
  type app.resource_type not null,
  keywords text[] not null default '{}',  -- matched against unit/topic titles
  language text not null default 'en',
  licence text,
  link_status app.link_status not null default 'unchecked',
  http_status integer,
  final_url text,
  checked_at timestamptz,
  added_by uuid references app.profiles (id) on delete set null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index resource_catalogue_added_by_idx on app.resource_catalogue (added_by);
create trigger set_updated_at before update on app.resource_catalogue
  for each row execute function app.set_updated_at();

alter table app.resource_catalogue enable row level security;
grant select on app.resource_catalogue to authenticated, worker_app;
grant insert (title, url, publisher, type, keywords, language, licence, added_by)
  on app.resource_catalogue to authenticated;
grant update (title, url, publisher, type, keywords, language, licence)
  on app.resource_catalogue to authenticated;
grant delete on app.resource_catalogue to authenticated;
grant update (link_status, http_status, final_url, checked_at) on app.resource_catalogue to worker_app;

create policy resource_catalogue_read on app.resource_catalogue for select to authenticated
  using ((select app.is_active_user()));
create policy resource_catalogue_admin_insert on app.resource_catalogue for insert to authenticated
  with check ((select app.has_role('admin')) and added_by = (select app.current_user_id()));
create policy resource_catalogue_admin_update on app.resource_catalogue for update to authenticated
  using ((select app.has_role('admin'))) with check ((select app.has_role('admin')));
create policy resource_catalogue_admin_delete on app.resource_catalogue for delete to authenticated
  using ((select app.has_role('admin')));
create policy worker_read on app.resource_catalogue for select to worker_app using (true);
create policy worker_update on app.resource_catalogue for update to worker_app using (true) with check (true);

-- ================================================================ resource lists
create table app.resource_lists (
  id uuid primary key default gen_random_uuid(),
  offering_id uuid not null references app.course_offerings (id) on delete cascade,
  syllabus_version_id uuid not null references app.syllabus_versions (id) on delete restrict,
  version integer not null default 1 check (version > 0),
  -- Changed only by app.approvals (wired in commit 3); 'draft' until then.
  status app.approval_state not null default 'draft',
  validation_report jsonb,  -- viit_rules.resources report
  workflow_execution_id uuid unique references ops.workflow_executions (id) on delete set null,
  created_by uuid references app.profiles (id) on delete set null,
  last_edited_by uuid references app.profiles (id) on delete set null,
  edited_by uuid[] not null default '{}',
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint resource_lists_offering_version_key unique (offering_id, version)
);
create index resource_lists_syllabus_version_id_idx on app.resource_lists (syllabus_version_id);
create index resource_lists_created_by_idx on app.resource_lists (created_by);
create index resource_lists_last_edited_by_idx on app.resource_lists (last_edited_by);
create trigger set_updated_at before update on app.resource_lists
  for each row execute function app.set_updated_at();
create trigger stamp_version_editor before insert or update on app.resource_lists
  for each row execute function app.stamp_version_editor();

-- ================================================================ resource items
create table app.resource_items (
  id uuid primary key default gen_random_uuid(),
  resource_list_id uuid not null references app.resource_lists (id) on delete cascade,
  unit_id uuid references app.units (id) on delete set null,
  topic_ids uuid[] not null default '{}',
  co_codes text[] not null default '{}',
  position integer not null default 0,
  source text not null
    check (source in ('youtube', 'openalex', 'wikipedia', 'arxiv', 'openlibrary', 'catalogue', 'faculty')),
  external_id text not null default '',
  url text not null check (url ~ '^https?://' and length(url) <= 2000),
  type app.resource_type not null,
  language text,
  -- our own data: what documents and the Sheet show (set by faculty at approval)
  confirmed_title text check (confirmed_title is null or length(confirmed_title) between 1 and 300),
  -- provider metadata (YouTube: refreshed within 30 days, nulled when gone/private)
  source_title text,
  source_description text,
  source_author text,
  source_published date,
  duration_s integer check (duration_s is null or duration_s >= 0),
  licence text,
  metadata_refreshed_at timestamptz,
  -- link checker
  link_status app.link_status not null default 'unchecked',
  http_status integer,
  final_url text,
  link_reason text,
  checked_at timestamptz,
  -- ranking (commit 2) and review
  ai_score numeric(4, 3) check (ai_score is null or ai_score between 0 and 1),
  ai_reason text,
  added_by text not null default 'source' check (added_by in ('source', 'faculty')),
  removed boolean not null default false,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint resource_items_list_url_key unique (resource_list_id, url)
);
create index resource_items_list_idx on app.resource_items (resource_list_id, position);
create index resource_items_unit_id_idx on app.resource_items (unit_id);
create index resource_items_youtube_refresh_idx on app.resource_items (metadata_refreshed_at)
  where source = 'youtube';
create trigger set_updated_at before update on app.resource_items
  for each row execute function app.set_updated_at();

create function app.resource_list_offering_id(rl uuid) returns uuid
language sql stable security definer set search_path = '' as $$
  select l.offering_id from app.resource_lists l where l.id = rl;
$$;
revoke execute on function app.resource_list_offering_id(uuid) from public;
grant execute on function app.resource_list_offering_id(uuid) to authenticated, worker_app;

-- Faculty + HoD only (no students, no IQAC for now: TODO(VIIT) #34). Client writes arrive
-- with the API in commit 3; until then only the worker writes.
alter table app.resource_lists enable row level security;
alter table app.resource_items enable row level security;
grant select on app.resource_lists, app.resource_items to authenticated;
grant select, insert on app.resource_lists, app.resource_items to worker_app;
grant update (validation_report) on app.resource_lists to worker_app;
-- The worker never writes confirmed_title (faculty's), added_by or removed.
grant update (unit_id, topic_ids, co_codes, position, type, language,
              source_title, source_description, source_author, source_published, duration_s,
              licence, metadata_refreshed_at,
              link_status, http_status, final_url, link_reason, checked_at,
              ai_score, ai_reason)
  on app.resource_items to worker_app;

create policy resource_lists_read on app.resource_lists for select to authenticated
  using (app.can_read_offering_content(offering_id));
create policy resource_items_read on app.resource_items for select to authenticated
  using (app.can_read_offering_content(app.resource_list_offering_id(resource_list_id)));
create policy worker_read on app.resource_lists for select to worker_app using (true);
create policy worker_insert on app.resource_lists for insert to worker_app with check (true);
create policy worker_update on app.resource_lists for update to worker_app
  using (status in ('draft', 'changes_requested')) with check (true);
create policy worker_read on app.resource_items for select to worker_app using (true);
create policy worker_insert on app.resource_items for insert to worker_app with check (true);
create policy worker_update on app.resource_items for update to worker_app using (true) with check (true);
