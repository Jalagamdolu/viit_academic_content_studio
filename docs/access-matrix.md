# Access matrix (who can do what)

The same rules are enforced twice:
1. **FastAPI**: `authorize(user, action, resource)` with the rule table in
   `packages/core/src/viit_core/access.py` (the worker re-checks with the same table).
2. **Postgres RLS**: policies in `supabase/migrations/*_rls_policies.sql` and
   `*_hod_separation_of_duties.sql`, proven by pgTAP in `supabase/tests/database/`.

When you change a rule, change both, add a row to `apps/api/tests/test_authz_matrix.py`
and a pgTAP assertion.

## Separation of duties
- Course content is **written only by the offering's assigned faculty**. A HoD writes content
  only on offerings where they are the assigned faculty.
- At department level a HoD **reads, comments, requests changes, approves and releases**. No edits.
- Nobody approves, requests changes on or releases something they own, created, submitted
  or **edited**. Editors are tracked in `last_edited_by` (every content row) and `edited_by[]`
  (syllabus versions and lesson plans), stamped by triggers from the JWT, so they cannot be forged.
- Status changes only through `app.approvals` (append-only), never by UPDATE.

## Tables
| Table group | faculty | HoD | IQAC | admin | worker_app | anon |
|---|---|---|---|---|---|---|
| departments, programs, regulations, calendars, templates, POs/PSOs | read | read | read | read + write | read | – |
| courses | read | read; write in own department | read | read + write | read | – |
| course_offerings | read own | read + write in own department | read all | read + write all | read | – |
| profiles | read own; edit own name | read own department's people | read own | read + write | read | – |
| user_roles | read own | read own department | read own | read + write | read | – |
| source_documents | read + write own offerings | **read** own department | – | – | read; update processing fields | – |
| syllabus, units, topics, COs | read + write own offerings while draft | **read** own department | read confirmed/locked | – | read; write drafts only | – |
| CO–PO mappings | read + write own (draft/confirmed) | **read** own department | read confirmed/locked | – | read; write AI suggestions only | – |
| lesson_plans, lesson_sessions | read + write own (draft / changes requested); never status | **read** own department | read approved/released | – | read; write drafts only | – |
| offering_timetable_slots | read own | read + write in own department | read | read + write | read | – |
| resource_lists, resource_items (Module 4) | read own (writes via the API in commit 3) | **read** own department | – | – | read; insert; update link/metadata/ranking columns, never `confirmed_title`/`removed` | – |
| resource_catalogue | read | read | read | read + write (link status: worker only) | read; update link columns | – |
| co_po_matrices (+ co_po_mappings) | read + write own while draft; confirm | **read** own department | read confirmed | – | read; AI suggestions into a draft only | – |
| course_files | create; refresh refs + checklist while draft / changes requested; never status | **read** own department | read approved/released | – | read | – |
| templates (versions) | read | read | read | upload (insert), activate; no delete, lint result fixed | read | – |
| output_versions | read own offerings | read own department | read approved/released | – | insert; update Drive columns only | – |
| lesson_sessions | edit **content columns only** (objective, method, activity, COs, references); never dates/topics; no insert/delete | read | read approved/released | – | create from the allocation | – |
| ops.checkpoint* (LangGraph) | – | – | – | – | full | – |
| output_versions | read own | read own department | read approved/released | – | read; insert | – |
| approvals | read; submit own | read; approve / request changes / release in own department, never where they had a hand | – | – | – | – |
| ops.audit_log | insert as self | insert as self | insert as self | insert; read | insert as worker | – |
| ops.workflow_executions (jobs) | read own | read own department's | – | resume via `app.resumable_jobs()` / `app.resume_job()` only (no direct read) | read + write | – |
| ops.llm_calls | – | – | – | read | read + insert (append-only) | – |
| exam schema | – | – | – | – | – | – |
| procrastinate schema | via `app.enqueue_*` functions only | same | – | – | full | – |

No role, including the database owner, can UPDATE, DELETE or TRUNCATE `ops.audit_log`,
`ops.llm_calls` or `app.approvals`. `worker_exam` has no grants until Module 2.

## Storage
| Bucket | Public | Who reads | Who writes |
|---|---|---|---|
| `course-files` | no | API (signed URLs for the **owner faculty only**, 5-minute expiry), worker | API (uploads), worker (derived PDFs) |
| `sealed-papers` | no | Module 2 | Module 2 |

There are no `storage.objects` policies for `anon` or `authenticated`: the browser cannot list,
read or write buckets directly. The API and worker use a server-side Storage key, never for
database access (see ADR 0007).

## API endpoints (Phase 3)
| Endpoint | faculty (owner) | HoD (department) | IQAC | admin |
|---|---|---|---|---|
| `POST /offerings/{id}/syllabus/uploads` | yes | only if assigned faculty | – | – |
| `GET /jobs/{id}` | own jobs | department jobs | – | – |
| `GET /jobs/resumable`, `POST /jobs/{id}/resume` (stopped by `LLM_QUOTA_EXHAUSTED` / `LLM_UNAVAILABLE`) | – | – | – | yes (ids, status, course code only; audit-logged) |
| `GET /offerings/{id}/syllabus/versions`, `GET /syllabus-versions/{id}` | yes | read | confirmed/locked only | – |
| `PUT /syllabus-versions/{id}/content` | draft only | – | – | – |
| `POST /syllabus-versions/{id}/confirm` | rules must pass | – | – | – |
| `POST /syllabus-versions/{id}/new-version` | yes | – | – | – |
| `GET /source-documents/{id}/view-url` | yes | – | – | – |
| `GET /syllabus-versions/{id}/co-po` | yes | read | confirmed only | – |
| `POST /syllabus-versions/{id}/co-po/suggest`, `PUT /co-po-matrices/{id}/cells`, `POST .../confirm` | yes (locked syllabus, draft matrix) | – | – | – |
| `POST /offerings/{id}/lesson-plans/generate` | yes (syllabus locked + matrix confirmed) | only if assigned faculty | – | – |
| `GET /offerings/{id}/lesson-plans`, `GET /lesson-plans/{id}` | yes | read | approved/released only | – |
| `PUT /lesson-plans/{id}/sessions` (content only) | draft / changes requested | – | – | – |
| `POST /lesson-plans/{id}/submit` | yes (rules must pass) | – | – | – |
| `POST /lesson-plans/{id}/approve`, `.../request-changes` | – | yes, never own work | – | – |
| `POST /lesson-plans/{id}/release` (queues Drive delivery + alert) | – | yes, approved only, never own work | – | – |
| `GET /outputs?entity_type=&entity_id=`, `GET /outputs/{id}/download` (signed URL, audit-logged) | own | department | approved/released only | – |
| `GET /outputs/{id}/download?format=answer_key_pdf` (lecture notes quiz key; never on Drive/Forms) | yes | yes | – | – |
| `GET /offerings/{id}/course-file`, `GET /course-files/{id}` | yes | read | approved/released only | – |
| `POST /offerings/{id}/course-files`, `POST /course-files/{id}/refresh`, `.../submit` | yes (submit: every required section done) | – | – | – |
| `POST /course-files/{id}/approve`, `.../request-changes`, `.../release` | – | yes, never own work | – | – |
| `GET /templates`, `POST /templates/{type}/versions`, `POST /templates/{id}/activate` | – | – | – | yes (activate: lint must pass) |
