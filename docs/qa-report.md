# QA report: 1 Dec 2026 (local stack, synthetic data)

Four testers ran in parallel. Each used its own browser session (separate origins so the
sign-ins did not interfere) and the API for file uploads. Window: 06:46-07:02 UTC. AI ran on
Gemini Flash-Lite (3.6 and 3.8 were out of daily quota) and on Groq for question papers and
resource ranking (dev-only). The 49 screenshots are in `C:\Users\jalag\Downloads\qa_screens\`
(`g<group>_<nn>_<what>.jpg`; they are not committed).

## Summary
| Group | Scope | Result |
|---|---|---|
| 1 | Module 1 + course file: syllabus upload, confirm, CO-PO, lesson plan, edit, submit, request changes, resubmit, approve, release, Word/PDF, email, course file, IQAC read-only | **8/8 passed** |
| 2 | Module 2 papers (draft, edit, duplicate check, submit, approve, watermarked + logged download, release sends nothing, no text in logs) and Module 4 resources (manual videos, submit, request changes, approve, release, Sheet CSV, email, SSRF) | **all passed** |
| 3 | Module 3: course PDF upload, lectures on "Stacks", "Circular queue", "Hashing", grounding, approve, render, release, quiz form, access | **passed, 1 P1** (fixed) |
| 4 | Security: cross-faculty URL/API access, IQAC, other-department HoD, separation of duties, admin, malicious uploads, XSS, double submit, sealed lane, auth | **all passed** |

**Bugs: 0 P0, 1 P1 (fixed), 15 P2 (6 fixed + 1 decided after QA), 13 P3.**

## Domain checks (Group 3, against the uploaded PDF)
| Fact | PDF | Generated | Verdict |
|---|---|---|---|
| Postfix `6 2 3 + * 4 -` | 26 | the procedure is described; the worked example is not used (the passage was cited) | not wrong; example missing (P3) |
| Circular queue, MAX=5, rear=4 | next rear = 0 | "if rear = 4 then the next enqueue sets rear to 0" [S1] | correct |
| h(k) = k mod 7, linear probing | 24 goes to slot 5 | "24 mod 7 = 3 collides, slots 3 and 4 taken, goes to slot 5" (slides) [S1] | correct |

Every quiz answer was found in its cited passage. Editing an answer so it is no longer in the
passage gives UNGROUNDED_ANSWER and blocks Submit (422).

## Security highlights (Group 4)
- **Cross-faculty access:** faculty_b gets 404 on all 20 reads and all 20 writes of faculty_a's
  items. hod_ece gets 404. IQAC gets released/approved items only; papers, materials and drafts
  return 403/404.
- **Separation of duties:** an owner can't approve (403); an HoD can't edit. pgTAP 006 and 012
  cover editor/self-approval.
- **Admin:** reads no course content; the admin pages work.
- **Uploads:** an exe renamed to .pdf gets 415, an empty file and a truncated PDF get 422, and
  nothing is stored.
- **XSS:** script and onerror payloads render as plain text.
- **Double submit:** a double-click on Submit records one approval; a second submit gets 409.
- **Sealed lane:** 0 sealed calls have stored responses, and the text of 12 questions appears
  nowhere in logs, the audit log or ops.
- **Auth:** an inactive user or a wrong domain gets 403; no token or a tampered token
  (including alg=none) gets 401.
- **SSRF (Group 2):** localhost, `db:5432`, 169.254.169.254, `[::1]`, 2130706433 and
  127.0.0.1:8088 are all blocked with the reason recorded.

## Bugs
### P1: fixed
1. **Releasing a second lecture overwrote the first one's Word/PDF on Drive.** File names were
   fixed ("TST101 Lecture notes.pdf"), and a re-release reused the previous file id.
   - **Fix (f64a936):**
     - Names now carry what and which version: "TST101 Lesson plan v3.pdf",
       "TST101 Lecture notes - Stacks v1.pdf" (+ its quiz form), "TST101 Course file v3.pdf",
       "TST101 Resources v2".
     - Every release creates new files; nothing is overwritten.
     - Older releases of the same item (same topic for lecture notes) move to
       `<Section folder>/Superseded`, and the database follows them.
     - This covers all modules' Drive deliveries.
   - **Re-tested live:** course file v3 was released and v2 moved to Superseded/. The Circular
     queue notes and quiz were delivered under versioned names. Unit tests cover the local
     Drive never overwriting and moving files.

### P2: fixed after QA (73f18ba), re-tested in the browser
- **Answer key out of the notes.** The lecture notes Word/PDF (template v2) print the quiz
  without answers. The key is a separate file ("Answer key (PDF)" in Documents) for the owner
  and the HoD only (faculty_b and IQAC get 404), and it never goes to Drive or Forms. Re-test:
  the notes docx has no "Answer:", the key has 8; only the notes and the quiz form were
  delivered.
- **Quiz options and the correct answer are editable.** Ticking an answer that is not in the
  cited passage shows "not supported by the cited passage" inline and hides Submit; ticking it
  back passes.
- **The approved paper page shows "Download watermarked PDF" by itself** once the render
  finishes (no reload).
- **Resources show the HoD's request-changes comment** to faculty: a banner plus History.
- **A link added while a re-check is queued is kept.** It reuses the queued job (202, same
  job id); before this it returned a 409 and the link was rolled back.
- **The link checker retries once immediately** on a network error before marking a link
  unreachable. One retry showed in the live worker log.
- **Decision:** IQAC reads approved/released lesson plans read-only; drafts stay hidden
  (CLAUDE.md now matches docs/access-matrix.md; pgTAP 018).

### P2: not fixed (listed)
1. Re-uploading an identical syllabus is silently de-duplicated: no new draft and no message.
2. On the lesson plan, the HoD's request-changes comment appears only in History at the bottom
   (no banner).
3. An extraction started outside the page (API or another tab) doesn't show as a running job.
4. "Release" is clickable while the Word/PDF are still being prepared.
5. The full cited passage can't be opened; only a ~300-character excerpt.
6. A second lecture generation while one is running returns 409 "Already exists" (shared lock).
    It should say "A lecture is already being generated".
7. IQAC and admin see the syllabus upload area and links to pages they can't open.
8. Raw "Something went wrong / Not found" for items the user can't access.

### P3: not fixed (listed)
- **Question papers:** numbering 1-6 is not shown in edit mode. The DUPLICATE issue shows at the
  top of the page, not next to the question. The watermark's "download #N" is the global log id,
  not a per-paper count.
- **Resources:** blocked links still show a clickable "open", and blocked manual items come
  ticked. A new manual link is invisible until its check finishes. The comment box still shows
  after approval, and the released page has no link to the Sheet.
- **Lecture material:** versions count across topics (v1 Stacks, v2 Circular queue, v3
  Hashing). `(cid:127)` bullet artefacts from the PDF text appear in chunks and excerpts. The
  postfix worked example isn't used in the notes. `ops.llm_calls.rules_passed` is NULL.
- **Other:**
  - The Drive folder title turns ":" into "-".
  - IQAC sees a misleading "Generate lesson plan" hint.
  - The CO-PO dropdowns may still look editable after confirming (not verified).
  - After signing in, the app returns to the previous user's last page.

## Also changed during QA
- Caddy now listens on localhost only by default (`CADDY_BIND`, 3fb4246). Before, Docker
  published it on all interfaces, so the app was reachable from the LAN. Local Supabase still
  publishes 54321/54322 on all interfaces (a Windows Firewall rule is the owner's to add).
- Dev-only `.env` (not committed):
  - `WORKER_EXAM_DATABASE_URL` added.
  - Question paper and resource ranking chains set to Groq for the click-through.
  - `GEMINI_CHAIN_NOTES` set to include Flash-Lite and Groq.
