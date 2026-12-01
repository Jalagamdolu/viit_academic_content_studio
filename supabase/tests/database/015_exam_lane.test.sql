-- Module 2 sealed lane: owner + HoD only (never IQAC, admin, other faculty, worker_app),
-- question bank unreadable by users, owner edits drafts only (never the tagger's fields),
-- submit needs a passing report, SoD on approval, approval queues the sealed render,
-- release delivers nothing, downloads logged only after approval and only as yourself.
\set faculty_a '{"sub":"a0000000-0000-4000-8000-000000000001","role":"authenticated"}'
\set faculty_b '{"sub":"a0000000-0000-4000-8000-000000000002","role":"authenticated"}'
\set hod_cse   '{"sub":"a0000000-0000-4000-8000-000000000003","role":"authenticated"}'
\set iqac_1    '{"sub":"a0000000-0000-4000-8000-000000000005","role":"authenticated"}'
\set admin_1   '{"sub":"a0000000-0000-4000-8000-000000000006","role":"authenticated"}'

begin;
select plan(22);
create function public.affected_rows(stmt text) returns integer language plpgsql as $fn$
declare n integer;
begin
  execute stmt;
  get diagnostics n = row_count;
  return n;
end;
$fn$;
grant execute on function public.affected_rows(text) to authenticated;

insert into exam.blueprints (id, name, spec)
values ('b1000000-0000-4000-8000-0000000000e1', 'pgtap blueprint',
        '{"parts": [{"name": "Part A", "count": 1, "marks_each": 2, "bloom_levels": ["L1"]}]}');
insert into exam.question_papers (id, offering_id, syllabus_version_id, blueprint_id, version, created_by)
values ('ef000000-0000-4000-8000-0000000000e1', 'e0000000-0000-4000-8000-000000000001',
        '5a000000-0000-4000-8000-000000000001', 'b1000000-0000-4000-8000-0000000000e1', 920,
        'a0000000-0000-4000-8000-000000000001');
insert into exam.paper_questions (id, paper_id, part, slot, text, marks)
values ('ef100000-0000-4000-8000-0000000000e1', 'ef000000-0000-4000-8000-0000000000e1', 'Part A', 1,
        'Define a stack.', 2);

-- ================================================================ owner
select set_config('request.jwt.claims', :'faculty_a', true);
select set_config('app.job_queue', 'pgtap_exam', true);
set local role authenticated;
select is((select count(*)::int from exam.question_papers where id = 'ef000000-0000-4000-8000-0000000000e1'), 1,
  'owner reads the paper');
select is(public.affected_rows($q$update exam.paper_questions set text = 'Define a queue.'
  where id = 'ef100000-0000-4000-8000-0000000000e1'$q$), 1, 'owner edits a draft question');
select throws_ok($$update exam.paper_questions set tagged_bloom = 'L1'$$, '42501', null,
  'the blind tags are the worker''s, not the client''s');
select throws_ok($$update exam.paper_questions set marks = 5$$, '42501', null,
  'marks come from the blueprint, never the client');
select throws_ok($$select count(*) from exam.question_bank$$, '42501', null,
  'users cannot read the question bank');
select throws_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'question_paper', 'ef000000-0000-4000-8000-0000000000e1', 920,
          'draft', 'submitted', 'a0000000-0000-4000-8000-000000000001')$$, '23514',
  'the question paper does not pass the rules', 'cannot submit while the rules fail');
select is(public.affected_rows($q$update exam.question_papers set validation_report = '{"passed": true}'
  where id = 'ef000000-0000-4000-8000-0000000000e1'$q$), 1, 'owner stores a passing report');
select lives_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'question_paper', 'ef000000-0000-4000-8000-0000000000e1', 920,
          'draft', 'submitted', 'a0000000-0000-4000-8000-000000000001')$$, 'owner submits');
select is(public.affected_rows($q$update exam.paper_questions set text = 'x'$q$), 0,
  'a submitted paper is locked for the owner');
select throws_ok($$insert into exam.download_log (paper_id, output_id, user_id, format)
  values ('ef000000-0000-4000-8000-0000000000e1', gen_random_uuid(), 'a0000000-0000-4000-8000-000000000001', 'pdf')$$,
  '42501', null, 'no download before approval');
reset role;

-- ================================================================ nobody else
select set_config('request.jwt.claims', :'faculty_b', true);
set local role authenticated;
select is((select count(*)::int from exam.paper_questions), 0, 'another faculty sees no questions');
reset role;
select set_config('request.jwt.claims', :'iqac_1', true);
set local role authenticated;
select is((select count(*)::int from exam.question_papers), 0, 'IQAC never sees question papers');
reset role;
select set_config('request.jwt.claims', :'admin_1', true);
set local role authenticated;
select is((select count(*)::int from exam.question_papers), 0, 'admin never sees question papers');
reset role;
select ok(not has_schema_privilege('worker_app', 'exam', 'usage'),
  'the ordinary worker cannot use the exam schema');
set local role worker_exam;
select set_config('pgtap.n', (select count(*) from exam.question_papers
  where id = 'ef000000-0000-4000-8000-0000000000e1')::text, true);
reset role;
select is(current_setting('pgtap.n')::int, 1, 'the sealed worker reads papers');
select ok(not has_table_privilege('worker_exam', 'app.lesson_plans', 'select'),
  'the sealed worker cannot read app tables');

-- ================================================================ HoD approves -> sealed render queued
select set_config('request.jwt.claims', :'hod_cse', true);
set local role authenticated;
select is((select count(*)::int from exam.paper_questions where paper_id = 'ef000000-0000-4000-8000-0000000000e1'), 1,
  'the HoD reads the questions');
select lives_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'question_paper', 'ef000000-0000-4000-8000-0000000000e1', 920,
          'submitted', 'approved', 'a0000000-0000-4000-8000-000000000003')$$, 'the HoD approves');
reset role;
select is((select count(*)::int from procrastinate.procrastinate_jobs
            where queue_name = 'pgtap_exam' and task_name = 'viit:paper_render'
              and args ->> 'entity_id' = 'ef000000-0000-4000-8000-0000000000e1'), 1,
  'approval queues the sealed render');

insert into exam.paper_outputs (id, paper_id, version, docx_path, pdf_path, docx_sha256, pdf_sha256)
values ('ef200000-0000-4000-8000-0000000000e1', 'ef000000-0000-4000-8000-0000000000e1', 920,
        'papers/x.docx', 'papers/x.pdf', repeat('a', 64), repeat('b', 64));
select set_config('request.jwt.claims', :'faculty_a', true);
set local role authenticated;
select lives_ok($$insert into exam.download_log (paper_id, output_id, user_id, format)
  values ('ef000000-0000-4000-8000-0000000000e1', 'ef200000-0000-4000-8000-0000000000e1',
          'a0000000-0000-4000-8000-000000000001', 'pdf')$$, 'owner downloads an approved paper (logged)');
select throws_ok($$insert into exam.download_log (paper_id, output_id, user_id, format)
  values ('ef000000-0000-4000-8000-0000000000e1', 'ef200000-0000-4000-8000-0000000000e1',
          'a0000000-0000-4000-8000-000000000003', 'pdf')$$, '42501', null,
  'a download is logged only as yourself');
reset role;

select set_config('request.jwt.claims', :'hod_cse', true);
set local role authenticated;
insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
values ('e0000000-0000-4000-8000-000000000001', 'question_paper', 'ef000000-0000-4000-8000-0000000000e1', 920,
        'approved', 'released', 'a0000000-0000-4000-8000-000000000003');
reset role;
select is((select count(*)::int from procrastinate.procrastinate_jobs
            where queue_name = 'pgtap_exam' and task_name = 'viit:deliver_output'), 0,
  'release delivers nothing (no Drive, no email)');

select * from finish();
rollback;
