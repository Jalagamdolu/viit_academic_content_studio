-- Decision (1 Dec 2026): IQAC reads approved/released lesson plans (and their sessions and
-- outputs) read-only; drafts, submitted and changes-requested versions stay hidden.
\set iqac_1 '{"sub":"a0000000-0000-4000-8000-000000000005","role":"authenticated"}'

begin;
select plan(5);
create function public.affected_rows(stmt text) returns integer language plpgsql as $fn$
declare n integer;
begin
  execute stmt;
  get diagnostics n = row_count;
  return n;
end;
$fn$;
grant execute on function public.affected_rows(text) to authenticated;

insert into app.lesson_plans (id, offering_id, syllabus_version_id, version, status, created_by)
values
  ('18000000-0000-4000-8000-0000000000a1', 'e0000000-0000-4000-8000-000000000001',
   '5a000000-0000-4000-8000-000000000001', 981, 'draft', 'a0000000-0000-4000-8000-000000000001'),
  ('18000000-0000-4000-8000-0000000000a2', 'e0000000-0000-4000-8000-000000000001',
   '5a000000-0000-4000-8000-000000000001', 982, 'submitted', 'a0000000-0000-4000-8000-000000000001'),
  ('18000000-0000-4000-8000-0000000000a3', 'e0000000-0000-4000-8000-000000000001',
   '5a000000-0000-4000-8000-000000000001', 983, 'approved', 'a0000000-0000-4000-8000-000000000001'),
  ('18000000-0000-4000-8000-0000000000a4', 'e0000000-0000-4000-8000-000000000001',
   '5a000000-0000-4000-8000-000000000001', 984, 'released', 'a0000000-0000-4000-8000-000000000001');
insert into app.lesson_sessions (lesson_plan_id, session_no, planned_date, title)
values ('18000000-0000-4000-8000-0000000000a1', 1, '2027-01-04', 'draft session'),
       ('18000000-0000-4000-8000-0000000000a4', 1, '2027-01-04', 'released session');

select set_config('request.jwt.claims', :'iqac_1', true);
set local role authenticated;
select is((select count(*)::int from app.lesson_plans where id::text like '18000000%' and status = 'approved'), 1,
  'IQAC reads an approved lesson plan');
select is((select count(*)::int from app.lesson_plans where id::text like '18000000%' and status = 'released'), 1,
  'IQAC reads a released lesson plan');
select is((select count(*)::int from app.lesson_plans where id::text like '18000000%' and status in ('draft', 'submitted')), 0,
  'IQAC never sees drafts or submitted plans');
select is((select count(*)::int from app.lesson_sessions where lesson_plan_id::text like '18000000%'), 1,
  'IQAC reads sessions of the released plan only');
select is(public.affected_rows($q$update app.lesson_sessions set objective = 'x'
  where lesson_plan_id = '18000000-0000-4000-8000-0000000000a4'$q$), 0, 'IQAC cannot edit a released plan');
reset role;

select * from finish();
rollback;
