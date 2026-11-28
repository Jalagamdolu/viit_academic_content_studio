# 0007. Server-side Storage key; browsers get signed URLs only

- Status: Accepted (Phase 3), please review
- Date: 2026-11-27

## Context
Syllabus uploads must be stored in a private Supabase Storage bucket. Storage has its own HTTP
API, separate from the (disabled) Data API. If browsers could call it with their user JWT, that
would be a second door to the data beside FastAPI (rule 3). The API connects to Postgres as
`api_app` and must never use service-role credentials for the database.

## Decision
- Buckets are private and have **no** `storage.objects` policies for `anon` or `authenticated`,
  so browsers cannot list, read or write files.
- The API and worker call the Storage API with a Supabase **secret key** (`SUPABASE_STORAGE_KEY`),
  through `viit_core.storage.SupabaseStorage` only. The key is never used for the database, never
  sent to the browser, and lives only in the VM `.env`.
- Every file operation is authorised in FastAPI first (`authorize()`), recorded in `ops.audit_log`,
  and paths are random (`<offering>/<uuid>.pdf`).
- The source PDF is shown to the **owner faculty only** through a signed URL (5-minute expiry).
- Buckets enforce size (20 MB) and type (PDF, DOCX) limits as a second line behind the API.

## Consequences
- Storage access is as strong as the API's checks; pgTAP asserts there are no browser policies.
- A leaked `SUPABASE_STORAGE_KEY` would expose files (and is a secret key): rotate it from the
  Supabase dashboard if exposed; it is on the deploy checklist.
- Alternative considered: per-user Storage RLS with the user's JWT. Rejected: it reopens a direct
  browser path to files and duplicates authorisation outside FastAPI.
