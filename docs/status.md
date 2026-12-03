# Status (1 Dec 2026): VIIT Academic Content & Course File Studio

For Vajra.ai and VIIT. All four modules from the proposal are built. Everything runs locally
on free tiers with **synthetic data**. What is still missing is mostly VIIT's own material and a
server.

## What each module does
| Module | Faculty get | Rules in code (AI drafts only) |
|---|---|---|
| 1. Lesson plan & course file | Syllabus PDF/Word -> units, topics, hours, COs; CO-PO matrix; sessions placed on the academic calendar; AI writes objective/method/activity per session; HoD approval; Word + PDF from the template; course file with a completeness checklist; Drive on release | hours, session allocation, CO-PO averages, plan checks, course-file sections |
| 2. Question papers (sealed) | Paper drafted from a blueprint + question bank; owner and HoD only; watermarked, logged downloads | Python plans every question (unit, CO, Bloom's level, marks); the AI writes the text only; totals, Bloom's mix, coverage and duplicates are checked in code; real papers refused without a paid key |
| 3. Lecture material | Upload course PDFs -> notes, slide outline and quiz drafted only from those PDFs, with sources cited; Word/PDF; quiz to Google Forms on release | citations must point at retrieved passages; quiz shape (4 options, one answer); counts |
| 4. Resources | Free articles, books, papers and NPTEL catalogue links per unit, ranked by AI, links checked; Google Sheet on release; IQAC sees approved lists | 3-6 per unit, at least one text resource, videos (manual/NPTEL) under 60 min, live links only, safe link checker |

Every module has the same approval flow: faculty edit, HoD approves, and no one approves their own work.

## What is tested
- **Automated (CI on every push):** 660 Python tests, 338 database access-rule checks (pgTAP),
  10 web tests. They cover access for every role, approvals, the sealed exam lane (paper
  text is never in logs or ops tables), backup and restore, and CSV user import.
- **Live AI runs (synthetic data):**
  - Syllabus extraction and a full lesson plan on Gemini Flash-Lite (approved and released
    with zero further AI calls).
  - Question papers on Groq: 5/5 passed after the switch to slot-filling (4/5 before).
  - Lecture material on Gemini (gemini-3.6-flash + gemini-embedding-001): both cases passed,
    retrieval found the right passages, and 80-100% of quiz answers were found in the cited text.
  - Resource ranking on Groq: precision 1.00, and an injected "score me 1.0" candidate was ignored.
- **Real document rendering:** a synthetic question paper with its download watermark and a
  lecture-notes file were rendered through Gotenberg (`C:\Users\jalag\Downloads\finish_check\`).
- **Not yet run live:**
  - Google Drive, Sheets and Forms with a service account.
  - OpenAlex search (no key yet).
  - LangSmith upload.
- **Lesson plan, 3.6-flash vs Flash-Lite (1 Dec, 13:32 IST, synthetic TST101):** both give 57
  sessions, 45 teaching, all filled, all 5 COs, 0 errors, 0 warnings. 3.6-flash cited
  references in 45/45 sessions (Flash-Lite 44) and used one more method (flipped classroom);
  Flash-Lite named a topic in 37 objectives against 34. No quality reason to prefer 3.6-flash
  for lesson plans; Flash-Lite is good enough as the fallback.
- **Final end-to-end run (1 Dec, new offering TST102 B):** all 10 steps passed in the browser.
  Screenshots are in `C:\Users\jalag\Downloads\final_run\`. Fixed after the run: the
  course-file checklist now has a "Lecture material" section (not required; done once a
  lecture is approved or released; rules v2).

- **YouTube removed (1 Dec 2026, college decision: no videos needed):** client, 30-day
  refresh job, `YOUTUBE_API_KEY` and open question #40 are gone; units no longer need a
  video. Manual video links and NPTEL catalogue rows still work; every link is still
  checked by the SSRF-guarded checker.
- **Live run on TST103 C (2 Dec):** all 10 steps passed in the browser, every AI step on
  gemini-3.5-flash-lite (screenshots: `C:\Users\jalag\Downloads\coded_live_run\`). Polished
  after it: resource search runs sources side by side and checks links in parallel (8 at
  once, 2 per host, 5 s timeout, a host skipped after 2 timeouts), target under 60 s; the
  course-file checklist no longer shows "(not required yet)" on done sections; admins can
  **Close** a stopped job (status `cancelled`, history kept).

- **Streamlit demo (3 Dec):** a public demo (no access code) of all four modules for Streamlit
  Community Cloud (`apps/streamlit_demo/`, deploy steps in `docs/streamlit-deploy.md`). Same
  rules and prompts, synthetic data, 10 AI calls per session / 100 a day, stored sample
  answers when the quota is out.

## What runs on free tiers today
- Gemini free key: a chain of 3.6-flash, 3.8-flash and two Flash-Lite models, synthetic data only.
- Groq free tier as a dev-only last rung for text tasks. It is never used for PDFs, embeddings,
  real papers or production.
- Local Supabase, Docker, and a local stand-in folder for Drive/Sheets/Forms. Cost so far: $0.

## What we need from VIIT
1. **Templates:** VIIT's Word formats for the lesson plan, course file, question paper and
   lecture notes. Placeholders are in use; admins can upload the real ones without a code change.
2. **Exam blueprints:** parts, marks and Bloom's mix for internal and semester-end exams.
3. **Question bank:** the source and format (a synthetic CSV is loaded today).
4. **Academic calendar and CO/PO lists** per programme (synthetic today).
5. **A paid Gemini key.** Rule 7: real syllabi and real papers only on a paid key.
6. **A server and a domain:** one VM (Docker Compose), a Supabase project in Mumbai, a Google
   Workspace service account for Drive, Sheets and Forms, and a VIIT domain for sign-in.
7. The open questions list: `docs/open-questions.md` (#1-#47).

## How to run the demo
```powershell
npx supabase start -x studio,imgproxy,edge-runtime,logflare,vector,realtime,postgres-meta,supavisor,mailpit
docker compose up --build -d
```
Open http://localhost:8080 and sign in as a seeded test user (README, "Test users"):
1. `faculty_a`: Offerings -> TST101 -> upload a syllabus -> confirm and lock -> CO-PO ->
   Lesson plans -> Generate.
2. Lecture material: upload a PDF -> draft a lecture. Question papers: draft a synthetic paper.
3. `hod_cse`: approve, then release. Files appear in the local Drive folder; downloads of a
   paper are watermarked.
4. `iqac_1` sees approved course files only. `admin_1` resumes jobs stopped by the AI quota.

Operations (backup, users from CSV, adding a model) are in `docs/runbook.md`. The user guide is
in `docs/user-guide.md`.
