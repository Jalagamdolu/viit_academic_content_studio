-- Lecture notes: the quiz answers leave the notes (which may go to students) and go to a
-- separate answer-key file, rendered at approval into the private bucket and downloadable
-- by the owner faculty and the HoD only. It is never delivered to Drive or Forms.

alter table app.output_versions
  add column answer_key_docx_path text,
  add column answer_key_pdf_path text;

-- built-in lecture_material template v2: the quiz without answers (v1 stays for old outputs)
update app.templates set active = false, activated_at = null
 where name = 'lecture_material' and active;
insert into app.templates (id, name, version, storage_path, active, lint_passed, activated_at)
values ('7e000000-0000-4000-8000-000000000004', 'lecture_material', 'v2',
        'repo:lecture_material/v2/template.docx', true, true, now())
on conflict (id) do nothing;
