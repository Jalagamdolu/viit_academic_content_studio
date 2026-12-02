# User guide

Sign in with your VIIT Google account. What you see depends on your role. Everything the AI
writes is a **draft**: nothing leaves the studio until a person edits it and the HoD approves it.

---

## Faculty

**Start of semester**
1. **Offerings -> your course -> Syllabus.** Upload the syllabus (PDF or Word). The AI reads
   units, topics, hours and course outcomes. Fix anything marked in red, then **Confirm** and
   **Lock**. Everything else needs a locked syllabus.
2. **CO-PO.** Ask for suggestions, check every cell (0-3), **Confirm**. The averages are
   computed by the system, not the AI.
3. **Lesson plans -> Generate.** Sessions are placed on the academic calendar by the system;
   the AI writes objective, method, activity and references per session. Edit any session;
   the checks re-run on every save. **Submit to HoD** once the checks pass.
4. **Resources.** Free videos, articles and books are found and ranked per unit. Remove what
   you don't want, add your own links (they are checked first), **Re-check** links if needed,
   then submit.
5. **Course file.** Shows which sections are complete. Submit when nothing is missing.

**Lecture material** (Offering -> Lecture material)
- Upload the PDFs the course uses (text PDFs; scanned PDFs show "no text").
- Give a topic (and optionally a unit): you get notes, a slide outline and a quiz, each citing
  the passages it used (S1, S2...). Check the sources list, edit, submit.

**Question papers** (Offering -> Question papers): **confidential**
- Pick a blueprint and draft a paper. Only you and your HoD can see it; it never goes to
  Drive, email or chat. Marks come from the blueprint; the system checks totals, Bloom's mix
  and CO/unit coverage. Edit, then submit.
- Only **synthetic** papers can be drafted until VIIT configures a paid Gemini key.
- After approval, **Download watermarked PDF**: every copy carries your name, the time and a
  log number, and every download is recorded.

**If a job stops** ("AI service busy" or "quota used up"), your work is kept. The admin
resumes it; it continues where it stopped.

---

## HoD

- You see your department's courses, never other departments'.
- **Review**: open a submitted lesson plan, course file, resource list, lecture material or
  question paper. **Approve**, or **Request changes** with a comment (required).
- You cannot approve anything you created, submitted or edited (separation of duties); ask
  another HoD of the department to review it.
- **Release** an approved item to publish it: the PDF/DOCX goes to the department's Google
  Drive folder, resources to a Google Sheet, quizzes to a Google Form, and the faculty member
  and you get an email with links. Question papers are never released anywhere; you and the
  faculty member download watermarked copies.

---

## IQAC

- You can read **approved and released course files** (and the resource lists inside them),
  across departments, read-only.
- You never see drafts, lecture material or question papers.
- Download the PDF from the course file page; Drive links are in the release emails sent to
  faculty and HoDs.

---

## Admin

- **Users and roles**: people sign in with Google; roles (faculty/HoD/IQAC/admin, per
  department) are rows in `app.user_roles`. There is no roles page yet: add or remove them
  with a reviewed SQL migration/seed change (see `docs/access-matrix.md`).
- **Templates**: upload VIIT's Word templates (lesson plan, course file, lecture notes). Each
  upload is checked; only a version that passes can be activated. Old versions stay for
  documents already produced.
- **Jobs**: jobs stopped by the AI service (busy or out of daily quota) are listed. **Resume**
  once the quota resets (midnight US Pacific, 13:30 IST) or the service is back, or **Close**
  one that is no longer needed (it leaves the list; its history is kept).
- You cannot read question papers. Operations (start, stop, backups, models) are in
  `docs/runbook.md`.
