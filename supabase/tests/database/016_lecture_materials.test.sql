-- Module 3: pgvector present; owner + HoD only (no IQAC, no other faculty); chunks are
-- worker-only; owner edits drafts only; submit needs a passing report; SoD on approval;
-- approval queues the render, release the delivery (Drive + Form).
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

select ok(exists (select 1 from pg_extension where extname = 'vector'), 'pgvector is installed');
select ok(has_table_privilege('worker_app', 'app.material_chunks', 'select')
          and not has_table_privilege('authenticated', 'app.material_chunks', 'select'),
  'chunks are worker-only');

insert into app.source_documents (id, offering_id, storage_path, sha256, mime)
values ('d1000000-0000-4000-8000-0000000000f1', 'e0000000-0000-4000-8000-000000000001',
        'pgtap/material.pdf', repeat('c', 64), 'application/pdf');
insert into app.lecture_materials (id, offering_id, syllabus_version_id, topic, version, content, created_by)
values ('1f000000-0000-4000-8000-0000000000f1', 'e0000000-0000-4000-8000-000000000001',
        '5a000000-0000-4000-8000-000000000001', 'Stacks', 930, '{"notes": []}',
        'a0000000-0000-4000-8000-000000000001');

-- ================================================================ owner
select set_config('request.jwt.claims', :'faculty_a', true);
select set_config('app.job_queue', 'pgtap_materials', true);
set local role authenticated;
select lives_ok($$insert into app.material_sources (offering_id, source_document_id, title, created_by)
  values ('e0000000-0000-4000-8000-000000000001', 'd1000000-0000-4000-8000-0000000000f1', 'Notes.pdf',
          'a0000000-0000-4000-8000-000000000001')$$, 'owner adds a course PDF');
select throws_ok($$update app.material_sources set status = 'ready'$$, '42501', null,
  'ingest status is the worker''s');
select is(public.affected_rows($q$update app.lecture_materials set content = '{"notes": [], "quiz": []}'
  where id = '1f000000-0000-4000-8000-0000000000f1'$q$), 1, 'owner edits a draft');
select throws_ok($$update app.lecture_materials set sources = '[]'$$, '42501', null,
  'cited sources come from retrieval, not the client');
select throws_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'lecture_material', '1f000000-0000-4000-8000-0000000000f1', 930,
          'draft', 'submitted', 'a0000000-0000-4000-8000-000000000001')$$, '23514',
  'the lecture material does not pass the rules', 'cannot submit while the rules fail');
select is(public.affected_rows($q$update app.lecture_materials set validation_report = '{"passed": true}'
  where id = '1f000000-0000-4000-8000-0000000000f1'$q$), 1, 'owner stores a passing report');
select lives_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'lecture_material', '1f000000-0000-4000-8000-0000000000f1', 930,
          'draft', 'submitted', 'a0000000-0000-4000-8000-000000000001')$$, 'owner submits');
select is(public.affected_rows($q$update app.lecture_materials set content = '{}'$q$), 0,
  'submitted material is locked for the owner');
select throws_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'lecture_material', '1f000000-0000-4000-8000-0000000000f1', 930,
          'submitted', 'approved', 'a0000000-0000-4000-8000-000000000001')$$, '42501', null,
  'owner cannot approve own material');
reset role;

-- ================================================================ nobody else
select set_config('request.jwt.claims', :'faculty_b', true);
set local role authenticated;
select is((select count(*)::int from app.material_sources where offering_id = 'e0000000-0000-4000-8000-000000000001'), 0,
  'another faculty sees no sources');
reset role;
select set_config('request.jwt.claims', :'iqac_1', true);
set local role authenticated;
select is((select count(*)::int from app.lecture_materials), 0, 'IQAC sees no lecture material');
reset role;

-- ================================================================ HoD: approve -> render; release -> deliver
select set_config('request.jwt.claims', :'hod_cse', true);
set local role authenticated;
select is((select count(*)::int from app.lecture_materials where id = '1f000000-0000-4000-8000-0000000000f1'), 1,
  'the HoD reads it');
select lives_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'lecture_material', '1f000000-0000-4000-8000-0000000000f1', 930,
          'submitted', 'approved', 'a0000000-0000-4000-8000-000000000003')$$, 'the HoD approves');
select lives_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'lecture_material', '1f000000-0000-4000-8000-0000000000f1', 930,
          'approved', 'released', 'a0000000-0000-4000-8000-000000000003')$$, 'the HoD releases');
reset role;
select is((select array_agg(task_name order by id)::text from procrastinate.procrastinate_jobs
            where queue_name = 'pgtap_materials' and args ->> 'entity_id' = '1f000000-0000-4000-8000-0000000000f1'),
  '{viit:render_output,viit:deliver_output}', 'approval renders, release delivers');

select * from finish();
rollback;
