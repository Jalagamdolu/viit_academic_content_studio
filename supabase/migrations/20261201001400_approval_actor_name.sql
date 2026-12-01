-- Who approved, by name, readable by everyone who can read the approval row.
-- Faculty cannot read their HoD's profile (RLS), so the history showed "approved by" with no
-- name. The display name is now stored on the approval itself when it is written (by the
-- database, never by the client), and existing rows are filled in once.

alter table app.approvals add column actor_name text;

create function app.stamp_approval_actor_name()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  select coalesce(nullif(p.full_name, ''), p.email) into new.actor_name
    from app.profiles p where p.id = new.actor_id;
  return new;
end;
$$;
revoke execute on function app.stamp_approval_actor_name() from public;

create trigger approvals_actor_name before insert on app.approvals
  for each row execute function app.stamp_approval_actor_name();

-- one-time backfill of an append-only table: lift the guard for this statement only
alter table app.approvals disable trigger approvals_append_only;
update app.approvals a
   set actor_name = coalesce(nullif(p.full_name, ''), p.email)
  from app.profiles p
 where p.id = a.actor_id and a.actor_name is null;
alter table app.approvals enable trigger approvals_append_only;
