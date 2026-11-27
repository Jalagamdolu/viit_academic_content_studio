# 0004. Supabase Data API off; FastAPI is the only door

- Status: Accepted
- Date: 2026-11-27

## Context
Supabase can expose tables directly to the browser via its Data API (PostgREST). Our authorisation rules (faculty/HoD/IQAC, sealed papers) are easier to get right in one place.

## Decision
Disable the Data API in every Supabase project. The browser uses Supabase only for Auth. FastAPI verifies the JWT, loads roles and calls `authorize(user, action, resource)` on every route. RLS stays on as a backstop: each request transaction runs `SET LOCAL role` with the user's JWT claims.

## Consequences
- One authorisation layer to review and test, plus RLS as defence in depth.
- Every new screen needs an API endpoint; no shortcuts from the browser.
- pgTAP tests cover grants and RLS policies.
