-- Module 4 storage: who reads resource lists, the admin-only catalogue, and what the worker
-- may write (never the faculty-confirmed title).
\set faculty_a '{"sub":"a0000000-0000-4000-8000-000000000001","role":"authenticated"}'
\set faculty_b '{"sub":"a0000000-0000-4000-8000-000000000002","role":"authenticated"}'
\set hod_cse   '{"sub":"a0000000-0000-4000-8000-000000000003","role":"authenticated"}'
\set iqac_1    '{"sub":"a0000000-0000-4000-8000-000000000005","role":"authenticated"}'
\set admin_1   '{"sub":"a0000000-0000-4000-8000-000000000006","role":"authenticated"}'

begin;
select plan(16);
grant usage on schema extensions to worker_app;  -- pgTAP, inside this test only

insert into app.resource_lists (id, offering_id, syllabus_version_id, version)
values ('ae000000-0000-4000-8000-000000000001', 'e0000000-0000-4000-8000-000000000001',
        '5a000000-0000-4000-8000-000000000001', 900);
insert into app.resource_items (id, resource_list_id, source, external_id, url, type, confirmed_title)
values ('a1000000-0000-4000-8000-000000000001', 'ae000000-0000-4000-8000-000000000001', 'youtube',
        'SYNTH1', 'https://www.youtube.com/watch?v=SYNTH1', 'video', 'Faculty title');

-- ================================================================ reading lists and items
select set_config('request.jwt.claims', :'faculty_a', true);
set local role authenticated;
select is((select count(*)::int from app.resource_items where resource_list_id = 'ae000000-0000-4000-8000-000000000001'), 1,
  'owner faculty reads the items');
select throws_ok($$insert into app.resource_lists (offering_id, syllabus_version_id, version)
  values ('e0000000-0000-4000-8000-000000000001', '5a000000-0000-4000-8000-000000000001', 901)$$, '42501', null,
  'clients cannot create lists (the worker drafts them)');
select lives_ok($$update app.resource_items set confirmed_title = 'Faculty title'
  where id = 'a1000000-0000-4000-8000-000000000001'$$, 'owner faculty edits a draft item');
select is((select count(*)::int from app.resource_catalogue), 0, 'catalogue starts empty');
select throws_ok($$insert into app.resource_catalogue (title, url, type, added_by)
  values ('x', 'https://example.org/x', 'course', 'a0000000-0000-4000-8000-000000000001')$$, '42501', null,
  'faculty cannot add catalogue rows');
reset role;

select set_config('request.jwt.claims', :'hod_cse', true);
set local role authenticated;
select is((select count(*)::int from app.resource_lists where id = 'ae000000-0000-4000-8000-000000000001'), 1,
  'HoD of the department reads the list');
reset role;
select set_config('request.jwt.claims', :'faculty_b', true);
set local role authenticated;
select is((select count(*)::int from app.resource_items where resource_list_id = 'ae000000-0000-4000-8000-000000000001'), 0,
  'another faculty sees nothing');
reset role;
select set_config('request.jwt.claims', :'iqac_1', true);
set local role authenticated;
select is((select count(*)::int from app.resource_lists where id = 'ae000000-0000-4000-8000-000000000001'), 0,
  'IQAC sees nothing (faculty + HoD only for now)');
reset role;

-- ================================================================ catalogue: admin only
select set_config('request.jwt.claims', :'admin_1', true);
set local role authenticated;
select is((select count(*)::int from app.resource_lists where id = 'ae000000-0000-4000-8000-000000000001'), 0,
  'admin does not read course resource lists');
select lives_ok($$insert into app.resource_catalogue (title, url, publisher, type, keywords, added_by)
  values ('Synthetic NPTEL course page', 'https://example.org/course/ds', 'NPTEL', 'course',
          '{data,structures}', 'a0000000-0000-4000-8000-000000000006')$$, 'admin adds a catalogue row');
select throws_ok($$insert into app.resource_catalogue (title, url, type, added_by)
  values ('x', 'https://example.org/y', 'course', 'a0000000-0000-4000-8000-000000000001')$$, '42501', null,
  'admin cannot attribute a row to someone else');
select throws_ok($$update app.resource_catalogue set link_status = 'ok'$$, '42501', null,
  'link status is the checker''s, not the admin''s');
reset role;

-- ================================================================ worker
set local role worker_app;
select lives_ok($$update app.resource_items set link_status = 'gone', source_title = null
  where id = 'a1000000-0000-4000-8000-000000000001'$$, 'worker records link status and clears provider data');
select throws_ok($$update app.resource_items set confirmed_title = 'changed'$$, '42501', null,
  'worker never writes the faculty-confirmed title');
select throws_ok($$update app.resource_items set removed = true$$, '42501', null,
  'worker never removes items (faculty decide)');
reset role;
select is((select confirmed_title from app.resource_items where id = 'a1000000-0000-4000-8000-000000000001'),
  'Faculty title', 'our own data stays');

select * from finish();
rollback;
