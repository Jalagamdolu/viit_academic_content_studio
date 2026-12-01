-- YouTube is no longer a resource source (college decision, Dec 2026); videos stay as a type.
begin;
select plan(3);

select is(
  (select count(*)::int from pg_indexes
   where schemaname = 'app' and indexname = 'resource_items_youtube_refresh_idx'),
  0, 'the YouTube refresh index is gone');

insert into app.resource_lists (id, offering_id, syllabus_version_id, version)
values ('ae190000-0000-4000-8000-000000000001', 'e0000000-0000-4000-8000-000000000001',
        '5a000000-0000-4000-8000-000000000001', 919);

select throws_ok(
  $$insert into app.resource_items (resource_list_id, source, url, type)
    values ('ae190000-0000-4000-8000-000000000001', 'youtube',
            'https://www.youtube.com/watch?v=SYNTH19', 'video')$$,
  '23514', null, 'youtube is not an allowed source');

select lives_ok(
  $$insert into app.resource_items (resource_list_id, source, url, type, added_by)
    values ('ae190000-0000-4000-8000-000000000001', 'faculty',
            'https://nptel.ac.in/courses/SYNTH19', 'video', 'faculty')$$,
  'a video link added by faculty is still allowed');

select * from finish();
rollback;
