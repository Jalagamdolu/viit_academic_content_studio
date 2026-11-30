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
| 11 | Email/WhatsApp provider for alerts | Alerts | Waiting |
| 12 | Which search APIs are acceptable for the resource curator | Module 4 | To agree |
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
