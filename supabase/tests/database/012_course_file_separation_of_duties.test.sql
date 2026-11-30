-- Course files follow the same separation of duties as lesson plans (app.apply_approval):
-- no self-approval, and nobody who edited a version may approve / request changes / release it.
\set faculty_a '{"sub":"a0000000-0000-4000-8000-000000000001","role":"authenticated"}'
\set hod_cse   '{"sub":"a0000000-0000-4000-8000-000000000003","role":"authenticated"}'

begin;
select plan(9);

-- setup as the migration owner. Version 901: hod_cse is recorded as an editor (e.g. edited
-- before a rule change); version 902: untouched by the HoD.
insert into app.course_files (id, offering_id, version, created_by, checklist, edited_by)
values ('cf000000-0000-4000-8000-0000000000e1', 'e0000000-0000-4000-8000-000000000001', 901,
        'a0000000-0000-4000-8000-000000000001', '{"complete": true, "sections": []}',
        array['a0000000-0000-4000-8000-000000000001', 'a0000000-0000-4000-8000-000000000003']::uuid[]),
       ('cf000000-0000-4000-8000-0000000000e2', 'e0000000-0000-4000-8000-000000000001', 902,
        'a0000000-0000-4000-8000-000000000001', '{"complete": true, "sections": []}',
        array['a0000000-0000-4000-8000-000000000001']::uuid[]);

-- faculty_a submits both
select set_config('request.jwt.claims', :'faculty_a', true);
set local role authenticated;
select lives_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'course_file', 'cf000000-0000-4000-8000-0000000000e1', 901,
          'draft', 'submitted', 'a0000000-0000-4000-8000-000000000001')$$, 'faculty_a submits v901');
select lives_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'course_file', 'cf000000-0000-4000-8000-0000000000e2', 902,
          'draft', 'submitted', 'a0000000-0000-4000-8000-000000000001')$$, 'faculty_a submits v902');
-- the owner cannot approve their own course file
select throws_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'course_file', 'cf000000-0000-4000-8000-0000000000e2', 902,
          'submitted', 'approved', 'a0000000-0000-4000-8000-000000000001')$$, '42501', null,
  'faculty_a cannot approve own course file');
reset role;

-- hod_cse edited v901: may not approve, request changes on, or (later) release it
select set_config('request.jwt.claims', :'hod_cse', true);
set local role authenticated;
select throws_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'course_file', 'cf000000-0000-4000-8000-0000000000e1', 901,
          'submitted', 'approved', 'a0000000-0000-4000-8000-000000000003')$$, '42501',
  'an editor of this version cannot approve it', 'an editor cannot approve the course file');
select throws_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id, comment)
  values ('e0000000-0000-4000-8000-000000000001', 'course_file', 'cf000000-0000-4000-8000-0000000000e1', 901,
          'submitted', 'changes_requested', 'a0000000-0000-4000-8000-000000000003', 'x')$$, '42501',
  'an editor of this version cannot approve it', 'an editor cannot request changes either');
-- v902 (not edited by the HoD) is approved normally
select lives_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-000000000001', 'course_file', 'cf000000-0000-4000-8000-0000000000e2', 902,
          'submitted', 'approved', 'a0000000-0000-4000-8000-000000000003')$$, 'HoD approves an untouched version');
reset role;
select is((select status::text from app.course_files where id = 'cf000000-0000-4000-8000-0000000000e1'), 'submitted',
  'v901 stays submitted');

-- a HoD who is the assigned faculty of an offering cannot approve their own course file
insert into app.course_offerings (id, course_id, academic_year, semester, section, faculty_id)
values ('e0000000-0000-4000-8000-0000000000ef', 'c1000000-0000-4000-8000-000000000001', '2026-27', 3, 'F',
        'a0000000-0000-4000-8000-000000000003');
select set_config('request.jwt.claims', :'hod_cse', true);
set local role authenticated;
select lives_ok($$insert into app.course_files (id, offering_id, version, created_by, checklist)
  values ('cf000000-0000-4000-8000-0000000000e3', 'e0000000-0000-4000-8000-0000000000ef', 1,
          'a0000000-0000-4000-8000-000000000003', '{"complete": true, "sections": []}');
  insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-0000000000ef', 'course_file', 'cf000000-0000-4000-8000-0000000000e3', 1,
          'draft', 'submitted', 'a0000000-0000-4000-8000-000000000003')$$,
  'hod_cse, as assigned faculty, creates and submits a course file');
select throws_ok($$insert into app.approvals (offering_id, entity_type, entity_id, entity_version, from_state, to_state, actor_id)
  values ('e0000000-0000-4000-8000-0000000000ef', 'course_file', 'cf000000-0000-4000-8000-0000000000e3', 1,
          'submitted', 'approved', 'a0000000-0000-4000-8000-000000000003')$$, '42501',
  'self-approval is not allowed', 'and cannot approve it');
reset role;

select * from finish();
rollback;
