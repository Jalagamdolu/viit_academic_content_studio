-- Phase 3: storage bucket, enqueue function, locked syllabus immutability, llm_calls rules.
\set faculty_a '{"sub":"a0000000-0000-4000-8000-000000000001","role":"authenticated"}'
\set faculty_b '{"sub":"a0000000-0000-4000-8000-000000000002","role":"authenticated"}'
\set hod_cse   '{"sub":"a0000000-0000-4000-8000-000000000003","role":"authenticated"}'

begin;
grant usage on schema extensions to worker_app;
select plan(17);

-- ================================================================ storage
select is((select public from storage.buckets where id = 'course-files'), false, 'course-files bucket is private');
select is((select file_size_limit::bigint from storage.buckets where id = 'course-files'), 20971520::bigint,
  'bucket limit is 20 MB');
select is((select count(*)::int from pg_policies where schemaname = 'storage' and tablename = 'objects'
           and ('anon' = any (roles) or 'authenticated' = any (roles) or 'public' = any (roles))), 0,
  'no storage.objects policies for browsers: they cannot read or write files directly');

-- ================================================================ enqueue
insert into app.source_documents (id, offering_id, storage_path, sha256, mime, uploaded_by)
values ('d0c00000-0000-4000-8000-000000000001', 'e0000000-0000-4000-8000-000000000001',
        'e0000000-0000-4000-8000-000000000001/t.pdf', repeat('b', 64), 'application/pdf',
        'a0000000-0000-4000-8000-000000000001');

select set_config('request.jwt.claims', :'faculty_a', true);
set local role authenticated;
select is((select created from app.enqueue_job('viit:syllabus_extract', 'e0000000-0000-4000-8000-000000000001', '{}', 'syllabus_extract:d0c00000', 'k1', 'test_pgtap', 'd0c00000-0000-4000-8000-000000000001')), true,
  'owner faculty can enqueue extraction');
select is((select created from app.enqueue_job('viit:syllabus_extract', 'e0000000-0000-4000-8000-000000000001', '{}', 'syllabus_extract:d0c00000', 'k1', 'test_pgtap', 'd0c00000-0000-4000-8000-000000000001')), false,
  'same idempotency key returns the existing job');
select throws_ok($$select * from app.enqueue_job('viit:syllabus_extract', 'e0000000-0000-4000-8000-000000000001', '{}', 'syllabus_extract:d0c00000', 'k2', 'test_pgtap', 'd0c00000-0000-4000-8000-000000000001')$$,
  '23505', null, 'queueing lock: a second job for the same document is refused while one is queued');
select throws_ok($$select * from procrastinate.procrastinate_jobs$$, '42501', null,
  'users cannot read the queue directly');
select is((select count(*)::int from ops.workflow_executions where idempotency_key = 'k1'), 1,
  'owner sees their job');
reset role;

select is((select task_name from procrastinate.procrastinate_jobs j
           join ops.workflow_executions w on w.job_id = j.id where w.idempotency_key = 'k1'),
  'viit:syllabus_extract', 'job deferred under the worker''s task name');

select set_config('request.jwt.claims', :'hod_cse', true);
set local role authenticated;
select throws_ok($$select * from app.enqueue_job('viit:syllabus_extract', 'e0000000-0000-4000-8000-000000000001', '{}', 'syllabus_extract:d0c00000', 'k3', 'test_pgtap', 'd0c00000-0000-4000-8000-000000000001')$$,
  '42501', null, 'HoD cannot enqueue work on someone else''s offering');
select is((select count(*)::int from ops.workflow_executions where idempotency_key = 'k1'), 1,
  'HoD of the department sees the job');
reset role;

select set_config('request.jwt.claims', :'faculty_b', true);
set local role authenticated;
select is((select count(*)::int from ops.workflow_executions where idempotency_key = 'k1'), 0,
  'another faculty member does not see the job');
reset role;

-- ================================================================ locked syllabus is immutable
select set_config('request.jwt.claims', '', true);
select throws_ok($$update app.syllabus_versions set extracted_course_title = 'x'
  where id = '5a000000-0000-4000-8000-000000000002'$$, '42501', null,
  'a locked version cannot be changed, even by the owner role');
select throws_ok($$insert into app.units (syllabus_version_id, number, title)
  values ('5a000000-0000-4000-8000-000000000002', 7, 'x')$$, '42501', null, 'units of a locked version cannot be added');
select throws_ok($$update app.syllabus_versions set status = 'locked'
  where id = '5a000000-0000-4000-8000-000000000001'$$, '23514', null,
  'confirming requires a passing validation report');

-- ================================================================ llm_calls
select throws_ok($$insert into ops.llm_calls (model, prompt_name, prompt_version, schema_valid, sealed, response)
  values ('m', 'p', 'v1', true, true, '{"text": "secret"}')$$, '23514', null,
  'sealed calls can never store response text');
set local role worker_app;
select lives_ok($$insert into ops.llm_calls (model, prompt_name, prompt_version, schema_valid, item_key, attempt, response)
  values ('m', 'syllabus_extraction', 'v1', true, 'doc', 1, '{"units": []}')$$, 'worker records a reusable call');
reset role;

select * from finish();
rollback;
