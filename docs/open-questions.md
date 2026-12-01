# Open questions for VIIT (TODO list)

These details are **not invented** in code. Each has a `TODO(VIIT)` where it matters.

| # | Topic | Needed for | Status |
|---|---|---|---|
| 1 | Official Word templates: lesson plan, course file, question paper (and any others) | Modules 1, 2 | Waiting for VIIT |
| 2 | Exam blueprint(s): parts, marks per part, Bloom's level mix, CO/unit coverage rules, internal vs semester-end | Module 2 | Waiting |
| 3 | Academic calendar and **timetable** source (working days, holidays, exam weeks, last instruction day, periods per day, weekly slots per offering). Synthetic for now | Module 1 | Waiting |
| 4 | Sample syllabus PDFs (including scanned ones) per regulation | Module 1, extraction prompt | Waiting |
| 5 | PO / PSO lists per programme and CO–PO scale (e.g. 1–3) and attainment method | Module 1 | Waiting |
| 6 | Google Workspace domain(s) allowed to sign in (`ALLOWED_EMAIL_DOMAIN`), Google OAuth client for staging/production. Local uses email+password test users on `viit.test` | Auth | Waiting |
| 7 | Department list and who is HoD of each; IQAC members (institution-wide or per department?); admin owner | Roles | Waiting |
| 8 | Google Drive folder structure and auth method (service account vs domain-wide delegation) | Delivery | Waiting |
| 9 | Question bank format and where it lives today | Module 2 | Waiting |
| 10 | Watermark text and download-log fields required for sealed papers | Module 2 | Waiting |
| 11 | Email provider for alerts (email only) | Alerts | Waiting |
| 12 | Which search APIs are acceptable for the resource curator. **Assumed (Phase 6):** YouTube Data API, OpenAlex, Wikipedia, arXiv, Open Library + an admin catalogue (free tiers only; docs/resources.md) | Module 4 | Assumed, to confirm |
| 13 | Branding: logo and colours for the web app | Web | Waiting |
| 14 | Backup destination and retention policy | Ops | To agree |
| 15 | Programme and regulation codes (e.g. R20/R23), credits format | Courses | Waiting |
| 16 | Semester numbering on calendars and offerings (1–8 vs odd/even term); periods per day | Calendars | Waiting |
| 17 | Is a syllabus shared by all sections of a course, or confirmed per section? (stored per offering for now) | Module 1 | To agree |
| 18 | Who may release an approved document (HoD only, or also IQAC/Principal)? Release is HoD-only for now | Approvals | To agree |
| 19 | Who manages PO/PSO lists and calendars: admin only (current) or HoD for their department? | Roles | To agree |
| 20 | Should the admin (technical owner) be able to read course content for support? Currently no | Roles | To agree |
| 21 | Syllabus layout: are hours printed per topic, per unit, or only as a total? (Topic hours are required before confirming, so faculty fill them in if not printed) | Module 1 rules | Waiting |
| 22 | Approval to send real VIIT syllabi to Gemini on the paid key (synthetic data only until then) | Module 1 | Waiting |
| 23 | ~~After a syllabus is locked, may CO–PO mappings still change?~~ Answered: the CO–PO matrix has its own draft → confirmed status; confirming never unlocks the syllabus | Module 1 | Done |
| 24 | The list of teaching methods for lesson plans (config `lesson_methods`; synthetic list for now) | Module 1 | Waiting |
| 25 | Lab sessions: are they planned in the same lesson plan, a separate lab plan, or not at all? (labs are counted, not allocated, for now) | Module 1 | To agree |
| 26 | Is one theory slot one hour for every course? How are tutorials counted? | Allocation | Waiting |
| 27 | Who may release an approved lesson plan, and does release trigger Drive delivery (Phase 5)? | Approvals | To agree |
| 28 | Course file contents for NBA/NAAC: which sections, in what order, which are mandatory (`viit_rules.course_file.SECTIONS`; a synthetic list for now) | Course file | Waiting |
| 29 | Fonts and fields used by VIIT's real Word templates (install the fonts in `infra/gotenberg`; confirm `template_types` fields) | Documents | Waiting |
| 30 | **Assumption:** the free sources above only; Google Custom Search (closed, ends 1 Jan 2027) and Brave (card + storage needs a custom plan) are not used | Module 4 | Assumed, to confirm |
| 31 | **Assumption:** English-language resources only (`RESOURCES_LANGUAGE=en`) | Module 4 | Assumed, to confirm |
| 32 | **Assumption:** 3–6 resources per unit, at least 1 video and 1 text (book, notes or article); papers optional | Module 4 | Assumed, to confirm |
| 33 | **Assumption:** videos at most 60 minutes | Module 4 | Assumed, to confirm |
| 34 | **Assumption:** resource lists are for faculty + HoD only (no students, no IQAC) | Module 4 | Assumed, to confirm |
| 35 | **Assumption:** no scheduled re-check: links are checked when drafted/added and on a manual **Re-check**; a broken link is flagged, not re-approved | Module 4 | Assumed, to confirm |
| 36 | **Assumption:** if the AI quota runs out, faculty may pick from verified but unranked candidates by hand | Module 4 | Assumed, to confirm |
| 37 | **Assumption:** Sheet columns: Unit, Type, Title, Source, URL, Duration, COs, Added by, Link status, Checked at | Module 4 | Assumed, to confirm |
| 38 | **Assumption:** the trusted catalogue (NPTEL/SWAYAM/OCW/OpenStax pages) is seeded from `supabase/seed/app.resource_catalogue.csv` (starts empty; no admin UI) | Module 4 | Assumed, to confirm |
| 39 | May we link to NPTEL/SWAYAM course pages? (their terms say "All rights reserved"; we store links only, no content) | Module 4 | To ask (support-elearn@nptel.iitm.ac.in) |
| 40 | YouTube API terms ask for attribution and a privacy policy for apps using the API: does VIIT have a privacy-policy page we can link? | Module 4 | Waiting |
| 41 | Who owns the production API keys (Google Cloud project for YouTube, OpenAlex account)? Dev uses the developer's own free keys in `.env` | Module 4 | Waiting |
| 42 | VIIT's question paper template (header, instructions, OR-choices, signature lines). The repo ships a placeholder (`question_paper/v1`) | Module 2 | Waiting |
| 43 | Who may download an approved paper besides the owner and HoD (exam cell? CoE?), and should release hand it to them? Today: owner + HoD only, nothing is delivered | Module 2 | Waiting |
| 44 | Real question bank source and format (per course? shared?). Dev loads a synthetic CSV (`supabase/seed/exam.question_bank.csv`) | Module 2 | Waiting |
| 45 | VIIT's lecture notes format (header, sections, quiz layout). The repo ships a placeholder (`lecture_material/v1`) | Module 3 | Waiting |
| 46 | Expected size of lecture material: notes sections, slides per lecture, quiz questions (defaults in `viit_rules.materials`) | Module 3 | Waiting |
| 47 | Are scanned course PDFs common? v1 reads the text layer only; scans are marked `no_text` (OCR via Gemini PDF input would cost per page) | Module 3 | Waiting |
