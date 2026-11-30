-- LOCAL / CI ONLY. Synthetic data, clearly fake people and emails (*.test domains).
-- Never run against staging or production.
--
-- Test users (all share the local test password below; email + password sign-in):
--   faculty_a@viit.test  faculty (TST-CSE)       teaches offering A
--   faculty_b@viit.test  faculty (TST-ECE)       teaches offering B
--   hod_cse@viit.test    hod (TST-CSE) + faculty (TST-CSE)
--   hod_ece@viit.test    hod (TST-ECE)
--   iqac_1@viit.test     iqac
--   admin_1@viit.test    admin
--   inactive_1@viit.test faculty (TST-CSE), profile inactive  -> API 403
--   outsider_1@elsewhere.test  no roles, wrong domain          -> API 403

-- ---------------------------------------------------------------- local DB role passwords
alter role api_app password 'api-app-local-only';
alter role worker_app password 'worker-app-local-only';
alter role worker_exam password 'worker-exam-local-only';

-- ---------------------------------------------------------------- auth users
insert into auth.users (
  instance_id, id, aud, role, email, encrypted_password, email_confirmed_at,
  raw_app_meta_data, raw_user_meta_data, created_at, updated_at,
  confirmation_token, email_change, email_change_token_new, recovery_token
)
select
  '00000000-0000-0000-0000-000000000000', u.id, 'authenticated', 'authenticated', u.email,
  extensions.crypt('viit-local-test-password', extensions.gen_salt('bf')), now(),
  '{"provider":"email","providers":["email"]}'::jsonb,
  jsonb_build_object('full_name', u.full_name), now(), now(),
  '', '', '', ''
from (values
  ('a0000000-0000-4000-8000-000000000001'::uuid, 'faculty_a@viit.test',  'Test Faculty A'),
  ('a0000000-0000-4000-8000-000000000002'::uuid, 'faculty_b@viit.test',  'Test Faculty B'),
  ('a0000000-0000-4000-8000-000000000003'::uuid, 'hod_cse@viit.test',    'Test HoD CSE'),
  ('a0000000-0000-4000-8000-000000000004'::uuid, 'hod_ece@viit.test',    'Test HoD ECE'),
  ('a0000000-0000-4000-8000-000000000005'::uuid, 'iqac_1@viit.test',     'Test IQAC One'),
  ('a0000000-0000-4000-8000-000000000006'::uuid, 'admin_1@viit.test',    'Test Admin One'),
  ('a0000000-0000-4000-8000-000000000007'::uuid, 'inactive_1@viit.test', 'Test Inactive One'),
  ('a0000000-0000-4000-8000-000000000008'::uuid, 'outsider_1@elsewhere.test', 'Test Outsider One')
) as u (id, email, full_name);

insert into auth.identities (provider_id, user_id, identity_data, provider, last_sign_in_at, created_at, updated_at)
select u.id::text, u.id, jsonb_build_object('sub', u.id::text, 'email', u.email, 'email_verified', true),
       'email', now(), now(), now()
from auth.users u
where u.email like '%.test';

-- profiles were created by the auth.users trigger
update app.profiles set active = false where id = 'a0000000-0000-4000-8000-000000000007';

-- ---------------------------------------------------------------- organisation
insert into app.departments (id, code, name) values
  ('d0000000-0000-4000-8000-000000000001', 'TST-CSE', 'Computer Science (Test)'),
  ('d0000000-0000-4000-8000-000000000002', 'TST-ECE', 'Electronics (Test)');

insert into app.programs (id, department_id, code, name, degree) values
  ('b1000000-0000-4000-8000-000000000001', 'd0000000-0000-4000-8000-000000000001',
   'TST-BTECH-CSE', 'B.Tech Computer Science (Test)', 'B.Tech');

insert into app.regulations (id, code, name, effective_from_year) values
  ('c0000000-0000-4000-8000-000000000001', 'TST-R00', 'Test Regulation', 2026);

insert into app.user_roles (user_id, role, department_id) values
  ('a0000000-0000-4000-8000-000000000001', 'faculty', 'd0000000-0000-4000-8000-000000000001'),
  ('a0000000-0000-4000-8000-000000000002', 'faculty', 'd0000000-0000-4000-8000-000000000002'),
  ('a0000000-0000-4000-8000-000000000003', 'hod',     'd0000000-0000-4000-8000-000000000001'),
  ('a0000000-0000-4000-8000-000000000003', 'faculty', 'd0000000-0000-4000-8000-000000000001'),
  ('a0000000-0000-4000-8000-000000000004', 'hod',     'd0000000-0000-4000-8000-000000000002'),
  ('a0000000-0000-4000-8000-000000000005', 'iqac',    null),
  ('a0000000-0000-4000-8000-000000000006', 'admin',   null),
  ('a0000000-0000-4000-8000-000000000007', 'faculty', 'd0000000-0000-4000-8000-000000000001');

-- Synthetic outcomes. TODO(VIIT) #5: the real PO/PSO lists per programme.
insert into app.program_outcomes (program_id, code, statement) values
  ('b1000000-0000-4000-8000-000000000001', 'PO1', 'Synthetic PO: apply knowledge of computing fundamentals.'),
  ('b1000000-0000-4000-8000-000000000001', 'PO2', 'Synthetic PO: analyse problems and identify requirements.'),
  ('b1000000-0000-4000-8000-000000000001', 'PO3', 'Synthetic PO: design solutions and components.'),
  ('b1000000-0000-4000-8000-000000000001', 'PO4', 'Synthetic PO: investigate using experiments and data.'),
  ('b1000000-0000-4000-8000-000000000001', 'PO5', 'Synthetic PO: use modern tools appropriately.'),
  ('b1000000-0000-4000-8000-000000000001', 'PO6', 'Synthetic PO: communicate effectively in teams.');
insert into app.pso (program_id, code, statement) values
  ('b1000000-0000-4000-8000-000000000001', 'PSO1', 'Synthetic PSO: build efficient software systems.'),
  ('b1000000-0000-4000-8000-000000000001', 'PSO2', 'Synthetic PSO: apply data structures to real problems.');

-- ---------------------------------------------------------------- calendar (one synthetic term)
-- Classes 4 Jan - 24 Apr 2027; mid-term exam week 22-27 Feb; end exams from 26 Apr.
-- Sundays and four synthetic holidays are off; Saturdays have 4 periods.
-- TODO(VIIT) #3: the real academic calendar and its source.
insert into app.academic_calendars (id, name, academic_year, semester, start_date, end_date, last_instruction_date) values
  ('ca000000-0000-4000-8000-000000000001', 'Test Calendar 2026-27 Sem 3', '2026-27', 3,
   '2027-01-04', '2027-05-08', '2027-04-24');

insert into app.calendar_days (calendar_id, date, day_type, periods, note)
select 'ca000000-0000-4000-8000-000000000001', d::date,
       case when extract(isodow from d) = 7 then 'holiday'
            when d::date in ('2027-01-14', '2027-01-26', '2027-03-22', '2027-04-14') then 'holiday'
            when d::date between '2027-02-22' and '2027-02-27' then 'exam'
            when d::date >= '2027-04-26' then 'exam'
            else 'working' end::app.day_type,
       case when extract(isodow from d) = 7
              or d::date in ('2027-01-14', '2027-01-26', '2027-03-22', '2027-04-14')
              or d::date between '2027-02-22' and '2027-02-27'
              or d::date >= '2027-04-26' then 0
            when extract(isodow from d) = 6 then 4
            else 7 end,
       case when d::date in ('2027-01-14', '2027-01-26', '2027-03-22', '2027-04-14') then 'Synthetic holiday'
            when d::date between '2027-02-22' and '2027-02-27' then 'Mid-term exams' end
from generate_series('2027-01-04'::date, '2027-05-08'::date, interval '1 day') as d;

-- ---------------------------------------------------------------- courses and offerings
insert into app.courses (id, department_id, program_id, regulation_id, code, title, credits) values
  ('c1000000-0000-4000-8000-000000000001', 'd0000000-0000-4000-8000-000000000001',
   'b1000000-0000-4000-8000-000000000001', 'c0000000-0000-4000-8000-000000000001',
   'TST101', 'Test Course: Data Structures', 3),
  ('c1000000-0000-4000-8000-000000000002', 'd0000000-0000-4000-8000-000000000002',
   null, 'c0000000-0000-4000-8000-000000000001',
   'TST201', 'Test Course: Signals', 3);

insert into app.course_offerings (id, course_id, academic_year, semester, section, faculty_id, calendar_id) values
  ('e0000000-0000-4000-8000-000000000001', 'c1000000-0000-4000-8000-000000000001', '2026-27', 3, 'A',
   'a0000000-0000-4000-8000-000000000001', 'ca000000-0000-4000-8000-000000000001'),
  ('e0000000-0000-4000-8000-000000000002', 'c1000000-0000-4000-8000-000000000002', '2026-27', 3, 'A',
   'a0000000-0000-4000-8000-000000000002', 'ca000000-0000-4000-8000-000000000001');

-- Weekly timetable (synthetic). TODO(VIIT) #3: the real timetable source.
insert into app.offering_timetable_slots (offering_id, weekday, start_period, periods, kind) values
  ('e0000000-0000-4000-8000-000000000001', 1, 2, 1, 'theory'),
  ('e0000000-0000-4000-8000-000000000001', 2, 3, 1, 'theory'),
  ('e0000000-0000-4000-8000-000000000001', 3, 1, 1, 'theory'),
  ('e0000000-0000-4000-8000-000000000001', 5, 4, 1, 'theory'),
  ('e0000000-0000-4000-8000-000000000001', 4, 5, 3, 'lab'),
  ('e0000000-0000-4000-8000-000000000002', 2, 1, 1, 'theory'),
  ('e0000000-0000-4000-8000-000000000002', 4, 2, 1, 'theory'),
  ('e0000000-0000-4000-8000-000000000002', 5, 1, 1, 'theory');

-- ---------------------------------------------------------------- content
-- Offering A (CSE, faculty_a): everything still draft.
insert into app.syllabus_versions (id, offering_id, version, status, created_by) values
  ('5a000000-0000-4000-8000-000000000001', 'e0000000-0000-4000-8000-000000000001', 1, 'draft',
   'a0000000-0000-4000-8000-000000000001');
insert into app.units (id, syllabus_version_id, number, title, planned_hours, position) values
  ('0a000000-0000-4000-8000-000000000001', '5a000000-0000-4000-8000-000000000001', 1, 'Synthetic Unit 1', 10, 1);
insert into app.topics (unit_id, title, planned_hours, position) values
  ('0a000000-0000-4000-8000-000000000001', 'Synthetic topic 1.1', 2, 1);
insert into app.course_outcomes (id, syllabus_version_id, code, statement, position) values
  ('c0c00000-0000-4000-8000-000000000001', '5a000000-0000-4000-8000-000000000001', 'CO1', 'Synthetic course outcome.', 1);
insert into app.lesson_plans (id, offering_id, syllabus_version_id, version, status, created_by) values
  ('1e000000-0000-4000-8000-000000000001', 'e0000000-0000-4000-8000-000000000001',
   '5a000000-0000-4000-8000-000000000001', 1, 'draft', 'a0000000-0000-4000-8000-000000000001');
insert into app.lesson_sessions (lesson_plan_id, session_no, planned_date, period, title) values
  ('1e000000-0000-4000-8000-000000000001', 1, '2027-01-04', 1, 'Synthetic session 1');

-- Offering B (ECE, faculty_b): locked syllabus, approved lesson plan, one output.
-- Built as a draft, then locked (locked versions are immutable, children included).
insert into app.syllabus_versions (id, offering_id, version, status, created_by, validation_report) values
  ('5a000000-0000-4000-8000-000000000002', 'e0000000-0000-4000-8000-000000000002', 1, 'draft',
   'a0000000-0000-4000-8000-000000000002', '{"rules_version": "syllabus-rules-v1", "passed": true, "issues": []}');
insert into app.units (id, syllabus_version_id, number, title, planned_hours, position) values
  ('0a000000-0000-4000-8000-000000000002', '5a000000-0000-4000-8000-000000000002', 1, 'Synthetic Unit B1', 8, 1);
insert into app.course_outcomes (id, syllabus_version_id, code, statement, position) values
  ('c0c00000-0000-4000-8000-000000000002', '5a000000-0000-4000-8000-000000000002', 'CO1', 'Synthetic ECE outcome.', 1);
update app.syllabus_versions set status = 'locked', confirmed_at = now(),
  confirmed_by = 'a0000000-0000-4000-8000-000000000002'
 where id = '5a000000-0000-4000-8000-000000000002';
-- A draft CO-PO matrix on the locked ECE syllabus.
insert into app.co_po_matrices (id, offering_id, syllabus_version_id, created_by) values
  ('3a000000-0000-4000-8000-000000000002', 'e0000000-0000-4000-8000-000000000002',
   '5a000000-0000-4000-8000-000000000002', 'a0000000-0000-4000-8000-000000000002');
insert into app.lesson_plans (id, offering_id, syllabus_version_id, version, status, created_by) values
  ('1e000000-0000-4000-8000-000000000002', 'e0000000-0000-4000-8000-000000000002',
   '5a000000-0000-4000-8000-000000000002', 1, 'approved', 'a0000000-0000-4000-8000-000000000002');
insert into app.lesson_sessions (lesson_plan_id, session_no, planned_date, period, title) values
  ('1e000000-0000-4000-8000-000000000002', 1, '2027-01-05', 2, 'Synthetic session B1');

insert into app.templates (id, name, version, storage_path, active) values
  ('7e000000-0000-4000-8000-000000000001', 'lesson_plan', 'v1', 'templates/lesson_plan/v1/placeholder.docx', true);

insert into app.output_versions (offering_id, entity_type, entity_id, version, template_id, docx_path, pdf_path) values
  ('e0000000-0000-4000-8000-000000000002', 'lesson_plan', '1e000000-0000-4000-8000-000000000002', 1,
   '7e000000-0000-4000-8000-000000000001', 'outputs/test/lp-b-v1.docx', 'outputs/test/lp-b-v1.pdf');
