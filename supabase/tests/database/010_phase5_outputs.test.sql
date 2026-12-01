-- Phase 5: course files (RLS, guard, completeness backstop), approvals queue render/deliver
-- jobs, template versions (lint before activation, admin only), output_versions grants.
\set faculty_a '{"sub":"a0000000-0000-4000-8000-000000000001","role":"authenticated"}'
\set faculty_b '{"sub":"a0000000-0000-4000-8000-000000000002","role":"authenticated"}'
\set hod_cse   '{"sub":"a0000000-0000-4000-8000-000000000003","role":"authenticated"}'
\set iqac_1    '{"sub":"a0000000-0000-4000-8000-000000000005","role":"authenticated"}'
\set admin_1   '{"sub":"a0000000-0000-4000-8000-000000000006","role":"authenticated"}'

begin;
select plan(28);

create function public.affected_rows(stmt text) returns integer language plpgsql as $fn$
declare n integer;
begin
  execute stmt;
  get diagnostics n = row_count;
  return n;
end;
$fn$;
grant execute on function public.affected_rows(text) to authenticated, worker_app;
grant usage on schema extensions to worker_app;  -- pgTAP, inside this test only

-- ================================================================ create (owner only)
select set_config('request.jwt.claims', :'faculty_a', true);
set local role authenticated;
select lives_ok($$insert into app.course_files (id, offering_id, version, created_by)
  values ('cf000000-0000-4000-8000-000000000001', 'e0000000-0000-4000-8000-000000000001', 900,
          'a0000000-0000-4000-8000-000000000001')$$, 'faculty_a creates a course file for own offering');
select throws_ok($$insert into app.course_files (offering_id, version, created_by)
  values ('e0000000-0000-4000-8000-000000000002', 900, 'a0000000-0000-4000-8000-000000000001')$$,
  '42501', null, 'faculty_a cannot create one for faculty_b''s offering');
select throws_ok($$update app.course_files set syllabus_version_id = '5a000000-0000-4000-8000-000000000001'
  where id = 'cf000000-0000-4000-8000-000000000001'$$, '23514', null,
  'a course file cannot use a syllabus that is not locked');
select throws_ok($$update app.course_files set status = 'approved'
  where id = 'cf000000-0000-4000-8000-000000000001'$$, '42501', null,
  'status changes only through approvals (column not granted)');
select throws_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'course_file', 'cf000000-0000-4000-8000-000000000001', 900,
          'draft', 'submitted', 'a0000000-0000-4000-8000-000000000001')$$, '23514',
  'the course file has missing sections', 'cannot submit while the checklist is incomplete');
select is(public.affected_rows($q$update app.course_files set checklist = '{"complete": true, "sections": []}'
  where id = 'cf000000-0000-4000-8000-000000000001'$q$), 1, 'faculty_a stores the checklist');
reset role;

-- ================================================================ who reads a draft
select set_config('request.jwt.claims', :'faculty_b', true);
set local role authenticated;
select is((select count(*)::int from app.course_files where id = 'cf000000-0000-4000-8000-000000000001'), 0,
  'faculty_b cannot see faculty_a''s course file');
reset role;
select set_config('request.jwt.claims', :'iqac_1', true);
set local role authenticated;
select is((select count(*)::int from app.course_files where id = 'cf000000-0000-4000-8000-000000000001'), 0,
  'IQAC cannot see a draft course file');
reset role;
select set_config('request.jwt.claims', :'hod_cse', true);
set local role authenticated;
select is((select count(*)::int from app.course_files where id = 'cf000000-0000-4000-8000-000000000001'), 1,
  'HoD reads the department''s course file');
select is(public.affected_rows($q$update app.course_files set checklist = '{}'
  where id = 'cf000000-0000-4000-8000-000000000001'$q$), 0, 'HoD cannot edit it');
reset role;

-- ================================================================ submit -> approve queues a render job
select set_config('request.jwt.claims', :'faculty_a', true);
select set_config('app.job_queue', 'pgtap_outputs', true);
set local role authenticated;
select lives_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'course_file', 'cf000000-0000-4000-8000-000000000001', 900,
          'draft', 'submitted', 'a0000000-0000-4000-8000-000000000001')$$, 'complete course file is submitted');
reset role;
select is((select count(*)::int from procrastinate.procrastinate_jobs where queue_name = 'pgtap_outputs'), 0,
  'submitting queues nothing');

select set_config('request.jwt.claims', :'hod_cse', true);
set local role authenticated;
select lives_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'course_file', 'cf000000-0000-4000-8000-000000000001', 900,
          'submitted', 'approved', 'a0000000-0000-4000-8000-000000000003')$$, 'HoD approves');
reset role;
select is((select status::text from app.course_files where id = 'cf000000-0000-4000-8000-000000000001'),
  'approved', 'the course file is approved');
select results_eq(
  $$select task_name::text, args->>'entity_type', (args->>'entity_version')::int from procrastinate.procrastinate_jobs
     where queue_name = 'pgtap_outputs'$$,
  $$values ('viit:render_output'::text, 'course_file'::text, 900)$$,
  'approval queued exactly one render job');
select is((select count(*)::int from ops.workflow_executions w
            join procrastinate.procrastinate_jobs j on j.id = w.job_id
           where j.queue_name = 'pgtap_outputs' and w.graph = 'render_output'
             and w.requested_by = 'a0000000-0000-4000-8000-000000000003'), 1,
  'the render execution is recorded for the approver');

select set_config('request.jwt.claims', :'faculty_a', true);
set local role authenticated;
select is(public.affected_rows($q$update app.course_files set checklist = '{}'
  where id = 'cf000000-0000-4000-8000-000000000001'$q$), 0, 'an approved course file is locked');
reset role;

select set_config('request.jwt.claims', :'iqac_1', true);
set local role authenticated;
select is((select count(*)::int from app.course_files where id = 'cf000000-0000-4000-8000-000000000001'), 1,
  'IQAC sees the approved course file');
reset role;

-- ================================================================ release queues delivery
select set_config('request.jwt.claims', :'hod_cse', true);
set local role authenticated;
select lives_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'course_file', 'cf000000-0000-4000-8000-000000000001', 900,
          'approved', 'released', 'a0000000-0000-4000-8000-000000000003')$$, 'HoD releases');
reset role;
select is((select count(*)::int from procrastinate.procrastinate_jobs
            where queue_name = 'pgtap_outputs' and task_name = 'viit:deliver_output'), 1,
  'release queued exactly one delivery job');
select is(app.entity_state('course_file', 'cf000000-0000-4000-8000-000000000001'), 'released'::app.approval_state,
  'entity_state knows course files');

-- ================================================================ templates
select is((select count(*)::int from app.templates where active and storage_path like 'repo:%'), 3,
  'built-in placeholder templates are active for every type (incl. lecture material)');
select throws_ok($$insert into app.templates (name, version, storage_path, active, lint_passed)
  values ('course_file', 'v99', 'x.docx', true, false)$$, '23514', null,
  'a version that failed the lint cannot be active');
select set_config('request.jwt.claims', :'faculty_a', true);
set local role authenticated;
select throws_ok($$insert into app.templates (name, version, storage_path) values ('lesson_plan', 'v98', 'x.docx')$$,
  '42501', null, 'faculty cannot add template versions');
reset role;
select set_config('request.jwt.claims', :'admin_1', true);
set local role authenticated;
select throws_ok($$update app.templates set lint_passed = true where version = 'v1'$$, '42501', null,
  'nobody changes a lint result after upload (column not granted)');
select throws_ok($$delete from app.templates where version = 'v1'$$, '42501', null,
  'template versions are kept (no delete)');
reset role;

-- ================================================================ output_versions: worker writes delivery columns only
set local role worker_app;
select lives_ok($$update app.output_versions set delivered_at = now() where false$$,
  'worker may record a delivery');
select throws_ok($$update app.output_versions set pdf_path = 'x' where false$$, '42501', null,
  'worker cannot rewrite where a rendered file lives');
reset role;

select * from finish();
rollback;
