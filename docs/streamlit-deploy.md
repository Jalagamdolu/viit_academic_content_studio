# Streamlit demo: run locally and deploy to Streamlit Community Cloud

A public, free demo of the coded app in `apps/streamlit_demo/` (`app.py` + `requirements.txt`).
**Synthetic data only.** It is a demo, not the product: no Postgres, worker or Gotenberg; state
lives in the visitor's browser session and is gone when the tab closes.

## What it shows
| Tab | Flow (same rules as the full app) |
|---|---|
| Syllabus | Sample TST101 PDF (or an upload, max 2 MB / 40 pages) -> Gemini extraction -> `validate_syllabus` -> faculty edit -> confirm and lock |
| CO–PO | AI suggests levels 0-3 -> Python keeps valid cells -> `compute_averages` + `validate_matrix` -> confirm |
| Lesson plan | `allocate` on the synthetic calendar + timetable -> AI drafts one unit per call -> `validate_lesson_plan` -> HoD |
| Question paper | `plan_slots` from the blueprint -> AI writes text -> blind tag call -> `check_paper` -> HoD; Faculty + HoD only; watermarked .docx; downloads logged |
| Lecture + quiz | Keyword retrieval over the sample notes PDF (the full app uses pgvector) -> AI draft with citations -> `check_material` (answers must be in the cited text) -> HoD; notes and answer key as separate .docx |
| Resources | Wikipedia search -> `filter_candidates` -> the worker's SSRF-guarded `LinkCheckRun` -> AI ranks -> 3-6 per unit -> `check_list` -> HoD |
| Audit log | Every action and AI call: ids, counts, statuses, prompt name/version, tokens. No document text |

- **Roles** (sidebar): Faculty edits and submits; HoD approves or requests changes (comment
  required) and cannot draft; IQAC sees approved/confirmed syllabus, CO–PO, lesson plan and
  resources only, never question papers or lecture material. No self-approval.
- **Open to everyone:** no access code or sign-in; the app opens straight away.
- **Limits:** 10 AI calls per session and 100 per day for the whole app
  (friendly message when reached); "Show sample result" replays stored model answers
  (`samples/cached.json`, recorded on gemini-3.5-flash-lite) so every tab works with no quota.
  The rules still run in code on the sample answers.
- **Memory:** about 190 MB on a local run (Community Cloud allows about 1 GB).

## Run locally
```powershell
uv venv apps/streamlit_demo/.venv --python 3.12
$env:VIRTUAL_ENV = "apps/streamlit_demo/.venv"; uv pip install -r apps/streamlit_demo/requirements.txt pytest
Copy-Item apps/streamlit_demo/.streamlit/secrets.toml.example apps/streamlit_demo/.streamlit/secrets.toml
```
No secret is required. The Gemini key can stay out of `secrets.toml` (gitignored): set it for
the shell only.
```powershell
cd apps/streamlit_demo
.venv/Scripts/streamlit run app.py
```
Streamlit reads `.streamlit/secrets.toml` from the folder you start it in, so start it inside
`apps/streamlit_demo`. Without a key the app still works with "Show sample result"; with
`$env:GEMINI_API_KEY` set in that shell, the AI buttons make real calls.

Tests: `uv run pytest apps/streamlit_demo/tests` (core logic, also in CI); the UI test
(`test_app_ui.py`, Streamlit AppTest) runs only in the demo venv:
`apps/streamlit_demo/.venv/Scripts/python -m pytest apps/streamlit_demo/tests`.

Re-record the sample answers (only after a prompt or schema change; synthetic data only,
about 16 AI calls; already stored steps are skipped, delete `samples/cached.json` to redo all):
```powershell
apps/streamlit_demo/.venv/Scripts/python apps/streamlit_demo/build_samples.py
```

## Deploy (exact clicks)
Before you start: a Google AI Studio API key for the demo (free tier is fine for synthetic
data; a separate key from production is best, so its quota and any leak stay apart). The app
is open to anyone with the link; the 10-per-session and 100-per-day limits cap the key's use.

1. Open https://share.streamlit.io and click **Continue with GitHub**. Sign in as the GitHub
   account that owns `Jalagamdolu/viit_academic_content_studio` and click **Authorize**.
   If the repo is private, allow Streamlit access to private repos when GitHub asks.
2. Click **Create app** (top right), then **Deploy a public app from GitHub**.
3. Fill in:
   - **Repository:** `Jalagamdolu/viit_academic_content_studio`
   - **Branch:** `main`
   - **Main file path:** `apps/streamlit_demo/app.py`
   - **App URL (optional):** for example `viit-content-studio-demo` (gives
     `https://viit-content-studio-demo.streamlit.app`).
4. Click **Advanced settings**:
   - **Python version:** `3.12`
   - **Secrets:** paste, with your own key:
     ```toml
     GEMINI_API_KEY = "your-demo-gemini-key"
     ```
     (optional second line `GEMINI_MODEL = "gemini-3.5-flash-lite"`)
   - Click **Save**.
5. Click **Deploy**. The first build installs `apps/streamlit_demo/requirements.txt` (the
   file next to the main file is used before the repo root's `uv.lock`) and takes 2-4 minutes.
6. Open the app URL (it opens directly) and run the check below.

### Check after deploy (2 minutes)
1. Banner "Demo with synthetic data — don't upload real documents" is visible and the tabs open
   straight away, with no access code.
2. Syllabus -> **Show sample result** -> **Confirm and lock**.
3. CO–PO -> **Suggest with AI**: the counter shows 1 / 10 (proves the key works).
4. Question paper -> **Show sample result**; switch role to **IQAC**: "visible to Faculty and
   HoD only".

### Later changes
- Push to `main`: the app redeploys by itself.
- Change secrets: app menu (**⋮**) -> **Settings** -> **Secrets** -> edit -> **Save** (restarts).
- If the key leaks, delete it in Google AI Studio and paste
  a new one.
- Stop the demo: **⋮** -> **Delete app** (the repo is untouched).

## Limits and differences from the full app
- No sign-in and no access code: anyone with the link can use it; roles are a switch, not
  accounts. Without a Gemini key the AI buttons say so and the sample results still work.
- Retrieval is keyword overlap, not embeddings; resources come from Wikipedia only.
- The 100/day counter is per app process (it resets if Community Cloud restarts the app).
- Word files use plain python-docx layouts, not the VIIT templates (TODO(VIIT) #1).
- Never upload real syllabi, question papers or student data: the free Gemini tier may use
  inputs to improve Google's products (rule 7: paid key for real data).
