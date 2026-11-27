# 0001. Vite + React over Next.js

- Status: Accepted
- Date: 2026-11-27

## Context
The UI is an authenticated internal tool for faculty, HoDs and IQAC. It needs no SEO, no server rendering and no server-side data access, because FastAPI is the only door to the data.

## Decision
Build a static single-page app with Vite, React, TypeScript, React Router and TanStack Query. Caddy serves the built files and reverse-proxies `/api/*` to FastAPI.

## Consequences
- One backend (FastAPI) instead of two; no Node server in production.
- Simpler mental model for a student team.
- No server components or SSR; acceptable for an internal tool.
