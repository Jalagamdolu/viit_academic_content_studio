-- Module 4: owner edits drafts only, faculty-added items start unchecked, submit needs a
-- passing report, SoD on approval, confirmed titles at approval, IQAC after approval only,
-- release (not approval) queues delivery.
\set faculty_a '{"sub":"a0000000-0000-4000-8000-000000000001","role":"authenticated"}'
\set faculty_b '{"sub":"a0000000-0000-4000-8000-000000000002","role":"authenticated"}'
\set hod_cse   '{"sub":"a0000000-0000-4000-8000-000000000003","role":"authenticated"}'
\set iqac_1    '{"sub":"a0000000-0000-4000-8000-000000000005","role":"authenticated"}'

begin;
select plan(17);
create function public.affected_rows(stmt text) returns integer language plpgsql as $fn$
declare n integer;
begin
  execute stmt;
  get diagnostics n = row_count;
  return n;
end;
$fn$;
grant execute on function public.affected_rows(text) to authenticated;

insert into app.resource_lists (id, offering_id, syllabus_version_id, version, created_by, validation_report)
values ('ae000000-0000-4000-8000-0000000000b1', 'e0000000-0000-4000-8000-000000000001',
        '5a000000-0000-4000-8000-000000000001', 910, 'a0000000-0000-4000-8000-000000000001',
        '{"passed": false}');
insert into app.resource_items (id, resource_list_id, source, url, type, source_title, link_status)
values ('a1000000-0000-4000-8000-0000000000b1', 'ae000000-0000-4000-8000-0000000000b1', 'wikipedia',
        'https://en.wikipedia.org/wiki/AVL_tree', 'article', 'AVL tree', 'ok');

-- ================================================================ owner edits a draft
select set_config('request.jwt.claims', :'faculty_a', true);
select set_config('app.job_queue', 'pgtap_resources', true);
set local role authenticated;
select is(public.affected_rows($q$update app.resource_items set removed = false, position = 1
  where id = 'a1000000-0000-4000-8000-0000000000b1'$q$), 1, 'owner edits a draft item');
select throws_ok($$update app.resource_items set link_status = 'ok'$$, '42501', null,
  'link status is the checker''s, not the client''s');
select lives_ok($$insert into app.resource_items (resource_list_id, url, type, confirmed_title, source, added_by)
  values ('ae000000-0000-4000-8000-0000000000b1', 'https://example.org/notes', 'notes', 'Notes', 'faculty', 'faculty')$$,
  'owner adds a URL');
select throws_ok($$insert into app.resource_items (resource_list_id, url, type, source, added_by)
  values ('ae000000-0000-4000-8000-0000000000b1', 'https://example.org/x', 'notes', 'wikipedia', 'source')$$,
  '42501', null, 'a client cannot pretend an item came from a source');
select throws_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'resource_list', 'ae000000-0000-4000-8000-0000000000b1', 910,
          'draft', 'submitted', 'a0000000-0000-4000-8000-000000000001')$$, '23514',
  'the resource list does not pass the rules', 'cannot submit while the rules fail');
select is(public.affected_rows($q$update app.resource_lists set validation_report = '{"passed": true}'
  where id = 'ae000000-0000-4000-8000-0000000000b1'$q$), 1, 'owner stores a passing report');
select lives_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'resource_list', 'ae000000-0000-4000-8000-0000000000b1', 910,
          'draft', 'submitted', 'a0000000-0000-4000-8000-000000000001')$$, 'owner submits');
select throws_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'resource_list', 'ae000000-0000-4000-8000-0000000000b1', 910,
          'submitted', 'approved', 'a0000000-0000-4000-8000-000000000001')$$, '42501', null,
  'owner cannot approve own list');
select is(public.affected_rows($q$update app.resource_items set removed = true$q$), 0,
  'a submitted list is locked for the owner');
select is((select added_by from app.resource_items where url = 'https://example.org/notes'), 'faculty',
  'faculty items are marked as such');
select is((select link_status::text from app.resource_items where url = 'https://example.org/notes'), 'unchecked',
  'faculty items start unchecked (the worker checks them)');
reset role;

select set_config('request.jwt.claims', :'faculty_b', true);
set local role authenticated;
select is((select count(*)::int from app.resource_items where resource_list_id = 'ae000000-0000-4000-8000-0000000000b1'), 0,
  'another faculty sees nothing');
reset role;
select set_config('request.jwt.claims', :'iqac_1', true);
set local role authenticated;
select is((select count(*)::int from app.resource_lists where id = 'ae000000-0000-4000-8000-0000000000b1'), 0,
  'IQAC does not see a submitted list');
reset role;

-- ================================================================ HoD approves -> titles confirmed; release -> delivery job
select set_config('request.jwt.claims', :'hod_cse', true);
set local role authenticated;
select lives_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'resource_list', 'ae000000-0000-4000-8000-0000000000b1', 910,
          'submitted', 'approved', 'a0000000-0000-4000-8000-000000000003');
  insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'resource_list', 'ae000000-0000-4000-8000-0000000000b1', 910,
          'approved', 'released', 'a0000000-0000-4000-8000-000000000003')$$, 'HoD approves and releases');
reset role;
select is((select confirmed_title from app.resource_items where id = 'a1000000-0000-4000-8000-0000000000b1'),
  'AVL tree', 'the title was copied into our own column at approval');
select results_eq(
  $$select task_name::text from procrastinate.procrastinate_jobs where queue_name = 'pgtap_resources' order by id$$,
  $$values ('viit:deliver_output'::text)$$,
  'release queued delivery; approval queued no render (no document for a list)');
select set_config('request.jwt.claims', :'iqac_1', true);
set local role authenticated;
select is((select count(*)::int from app.resource_items where resource_list_id = 'ae000000-0000-4000-8000-0000000000b1'), 2,
  'IQAC reads a released list');
reset role;

select * from finish();
rollback;
