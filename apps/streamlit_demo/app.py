"""VIIT Academic Content Studio: public Streamlit demo (synthetic data only).

The same flows and rules as the full app, without Postgres, the worker or Gotenberg:
AI drafts, viit_rules checks, faculty edit, the HoD approves or requests changes, IQAC sees
approved items only, and question papers stay with Faculty and HoD. State lives in this
browser session only.

    streamlit run apps/streamlit_demo/app.py
"""

from __future__ import annotations

import hmac
import os
from datetime import UTC, datetime
from typing import Any

import demo_core as c
import pandas as pd
import streamlit as st
from viit_schemas.lesson_plan import CoPoCell
from viit_schemas.llm.lecture_material import LectureMaterialV1
from viit_schemas.syllabus import CourseOutcomeIn, SyllabusContent, TopicIn, UnitIn

DEFAULT_MODEL = "gemini-3.5-flash-lite"
MAX_CODE_TRIES = 5

st.set_page_config(
    page_title="VIIT content studio demo", page_icon=":material/school:", layout="wide"
)


# ---------------------------------------------------------------- shared resources
@st.cache_resource
def daily_budget() -> c.DailyBudget:
    return c.DailyBudget()


@st.cache_data
def seed() -> dict[str, Any]:
    return c.load_seed()


@st.cache_data
def cached() -> dict[str, Any]:
    return c.load_cached()


@st.cache_data
def sample_pdf(name: str) -> bytes:
    return (c.SYLLABUS_PDF if name == "syllabus" else c.NOTES_PDF).read_bytes()


def secret(name: str) -> str:
    """st.secrets on Streamlit Cloud; an environment variable when testing locally."""
    try:
        value = str(st.secrets.get(name, "") or "")
    except Exception:  # no secrets file at all
        value = ""
    return value or os.environ.get(name, "")


ss = st.session_state
ss.setdefault("unlocked", False)
ss.setdefault("code_tries", 0)
ss.setdefault("items", {k: c.Item() for k in c.ITEMS})
ss.setdefault("audit", [])
ss.setdefault("calls", [])
ss.setdefault("budget", {"used": 0})
items: dict[str, c.Item] = ss["items"]


# ---------------------------------------------------------------- helpers
def audit(action: str, item: str, detail: str = "") -> None:
    """Who did what and when: ids, counts and statuses only, never document text."""
    ss["audit"].append(
        {
            "time": datetime.now(UTC).strftime("%H:%M:%S"),
            "user": c.USERS[role()],
            "role": role(),
            "action": action,
            "item": c.ITEMS.get(item, item),
            "detail": detail,
        }
    )


def role() -> str:
    r = ss.get("role", "Faculty")
    return r if r in c.ROLES else "Faculty"  # never trust the widget value alone


def record_call(rec: c.CallRecord) -> None:
    ss["calls"].append(rec.__dict__ | {"time": datetime.now(UTC).strftime("%H:%M:%S")})


def live_ask() -> c.Ask | None:
    key = secret("GEMINI_API_KEY")
    if not key:
        st.warning("No Gemini key is set for this demo. Use “Show sample result”.")
        return None
    model = secret("GEMINI_MODEL") or DEFAULT_MODEL
    return c.BudgetedAsk(c.GeminiAsk(key, model, record_call), ss["budget"], daily_budget())


def sample_ask() -> c.Ask:
    return c.CachedAsk(cached())


def remaining() -> int:
    return max(0, c.SESSION_AI_LIMIT - ss["budget"]["used"])


def run(label: str, fn: Any) -> Any:
    try:
        with st.spinner(label):
            return fn()
    except c.DemoError as exc:
        st.warning(str(exc))
        return None


def show_report(report: Any, *, title: str = "Rule checks (code, not AI)") -> None:
    errors, warnings = report.errors, report.warnings
    if report.passed:
        st.success(f"{title}: passed, {len(warnings)} warning(s).", icon=":material/check:")
    else:
        st.error(f"{title}: {len(errors)} error(s), {len(warnings)} warning(s).")
    if report.issues:
        st.dataframe(
            pd.DataFrame(
                [{"severity": i.severity.value, "code": i.code, "message": i.message}
                 for i in report.issues]
            ),
            hide_index=True,
            height=min(38 + 35 * len(report.issues), 260),
        )  # fmt: skip


STATUS_COLOR = {
    "empty": "gray", "draft": "blue", "submitted": "orange", "changes_requested": "red",
    "approved": "green", "confirmed": "green",
}  # fmt: skip


def status_line(key: str) -> None:
    it = items[key]
    with st.container(horizontal=True, vertical_alignment="center"):
        st.badge(it.status.replace("_", " "), color=STATUS_COLOR[it.status])
        st.caption(f"Version {it.version}" + (f" · from {it.source}" if it.source else ""))
    if it.status == "changes_requested" and it.comment:
        st.warning(it.comment, title="HoD asked for changes")


def approval_panel(key: str, rules_passed: bool) -> None:
    it, r = items[key], role()
    if it.status == "empty":
        return
    st.divider()

    def act(action: str, comment: str = "") -> None:
        try:
            detail = c.transition(key, it, action, r, rules_passed=rules_passed, comment=comment)
        except c.DemoError as exc:
            st.warning(str(exc))
            return
        if "current" in it.data:  # the edited version is what was submitted / locked
            it.data["base"] = it.data["current"]
        it.data["rev"] = it.data.get("rev", 0) + 1
        audit(action, key, detail)
        st.rerun()

    with st.container(horizontal=True):
        if r == "Faculty" and it.status in ("draft", "changes_requested"):
            label = "Confirm and lock" if key in c.CONFIRM_ONLY else "Submit to HoD"
            if st.button(label, key=f"submit_{key}", type="primary", disabled=not rules_passed,
                         icon=":material/send:"):  # fmt: skip
                act("confirm" if key in c.CONFIRM_ONLY else "submit")
            if not rules_passed:
                st.caption("Submitting needs every rule error fixed.")
        if (
            r == "Faculty"
            and it.status in ("approved", "confirmed")
            and st.button("Start a new version", key=f"newv_{key}", icon=":material/edit:")
        ):
            act("new_version")
        if r == "Faculty" and it.status == "submitted":
            st.info("Waiting for the HoD. Switch the role in the sidebar to review it.")
    if r == "HoD" and it.status == "submitted":
        comment = st.text_area(
            "Comment for the faculty (required to request changes)", key=f"comment_{key}"
        )
        with st.container(horizontal=True):
            if st.button("Approve", key=f"approve_{key}", type="primary",
                         icon=":material/verified:"):  # fmt: skip
                act("approve")
            if st.button("Request changes", key=f"reject_{key}", icon=":material/undo:"):
                act("request_changes", comment)


def gate(key: str) -> bool:
    """False (and a note) when this role may not see the item in its current state."""
    if c.can_view(role(), key, items[key].status):
        return True
    if key in c.SEALED:
        st.info("Question papers are visible to Faculty and HoD only.", icon=":material/lock:")
    else:
        st.info("IQAC sees approved items only. Nothing approved here yet.", icon=":material/lock:")
    return False


def syllabus() -> SyllabusContent | None:
    it = items["syllabus"]
    if it.status != "confirmed":
        return None
    return SyllabusContent.model_validate(it.data["current"])


def need_syllabus() -> SyllabusContent | None:
    content = syllabus()
    if content is None:
        st.info("Confirm the syllabus first (Syllabus tab).", icon=":material/arrow_back:")
    return content


def is_sample_course() -> bool:
    return bool(items["syllabus"].data.get("sample"))


def faculty_can_edit(key: str) -> bool:
    return c.can_edit(role(), items[key].status)


def ai_buttons(key: str, label: str, calls: int, *, sample: bool = True) -> tuple[bool, bool]:
    """(AI clicked, sample clicked). Faculty only, while the item is editable."""
    if not faculty_can_edit(key):
        return False, False
    with st.container(horizontal=True):
        ai = st.button(
            f"{label} ({calls} AI call{'s' if calls > 1 else ''})",
            key=f"ai_{key}",
            type="primary",
            icon=":material/auto_awesome:",
            disabled=remaining() < calls,
        )
        smp = st.button(
            "Show sample result", key=f"sample_{key}", icon=":material/inventory_2:",
            disabled=not sample,
        )  # fmt: skip
    if remaining() < calls:
        st.caption("AI calls for this session are used up; the sample result still works.")
    return ai, smp


# ---------------------------------------------------------------- sidebar: gate and role
with st.sidebar:
    st.header("VIIT content studio", anchor=False)
    st.caption("Public demo · synthetic data · nothing is saved")
    if not ss["unlocked"]:
        expected = secret("DEMO_ACCESS_CODE")
        with st.form("gate"):
            code = st.text_input("Access code", type="password")
            go = st.form_submit_button("Enter", type="primary")
        if go:
            ss["code_tries"] += 1
            if not expected:
                st.error("The demo owner has not set DEMO_ACCESS_CODE.")
            elif ss["code_tries"] > MAX_CODE_TRIES:
                st.error("Too many tries. Reload the page later.")
            elif hmac.compare_digest(code.encode(), expected.encode()):
                ss["unlocked"] = True
                st.rerun()
            else:
                st.error("Wrong access code.")
    else:
        st.segmented_control(
            "Role", c.ROLES, key="role", default="Faculty", required=True,
            help="Switch roles to act as faculty, HoD or IQAC.",
        )  # fmt: skip
        st.caption(f"Signed in as **{c.USERS[role()]}** (demo user)")
        st.metric("AI calls this session", f"{ss['budget']['used']} / {c.SESSION_AI_LIMIT}")
        st.metric("AI calls today (all visitors)", f"{daily_budget().used()} / {c.DAILY_AI_LIMIT}")
        st.caption(f"Model: {secret('GEMINI_MODEL') or DEFAULT_MODEL}")
        if st.button("Reset the demo", icon=":material/restart_alt:"):
            for k in ("items", "audit", "calls"):
                ss.pop(k, None)
            st.rerun()

st.warning("Demo with synthetic data — don't upload real documents.", icon=":material/science:")
st.title("Academic content and course file studio", anchor=False)
st.caption(
    "AI drafts, code checks, people decide. Course TST101 (synthetic). "
    "Every number (hours, sessions, marks, averages, coverage) is computed in Python."
)
if not ss["unlocked"]:
    st.info("Enter the access code in the sidebar to start.", icon=":material/key:")
    st.stop()

tabs = st.tabs(
    ["Syllabus", "CO–PO", "Lesson plan", "Question paper", "Lecture + quiz", "Resources",  # noqa: RUF001
     "Audit log"]
)  # fmt: skip


# ---------------------------------------------------------------- 1. syllabus
def content_from_tables(topics: pd.DataFrame, cos: pd.DataFrame, base: SyllabusContent) -> Any:
    units: dict[tuple[int, str], list[TopicIn]] = {}
    for row in topics.to_dict("records"):
        if not str(row.get("Topic") or "").strip():
            continue
        key = (int(row.get("Unit") or 0), str(row.get("Unit title") or "").strip())
        hours = row.get("Hours")
        units.setdefault(key, []).append(
            TopicIn(title=str(row["Topic"]).strip(), hours=None if pd.isna(hours) else hours)
        )
    return base.model_copy(
        update={
            "units": [
                UnitIn(number=n, title=t, hours=sum(x.hours or 0 for x in ts), topics=ts)
                for (n, t), ts in units.items()
            ],
            "course_outcomes": [
                CourseOutcomeIn(code=str(r["Code"]).strip(), statement=str(r["Statement"]).strip())
                for r in cos.to_dict("records")
                if str(r.get("Code") or "").strip()
            ],
        }
    )


with tabs[0]:
    key = "syllabus"
    it = items[key]
    st.subheader("Syllabus PDF → units, topics, hours, COs", anchor=False)
    st.caption("AI extracts; Python checks hours, numbering, codes and the text layer.")
    if gate(key):
        status_line(key)
        if faculty_can_edit(key):
            src = st.segmented_control(
                "Syllabus source", ["Sample TST101 syllabus", "Upload a PDF"],
                default="Sample TST101 syllabus", key="syl_src", required=True,
            )  # fmt: skip
            pdf = sample_pdf("syllabus")
            if src == "Upload a PDF":
                up = st.file_uploader("Syllabus PDF (synthetic only, max 2 MB)", type=["pdf"])
                pdf = up.getvalue() if up else b""
            ai, smp = ai_buttons(key, "Extract with AI", 1, sample=src != "Upload a PDF")
            ask = live_ask() if ai and pdf else (sample_ask() if smp else None)
            if ai and not pdf:
                st.warning("Choose a PDF first.")
            if ask is not None:
                content = run("Extracting…", lambda: c.extract_syllabus(ask, pdf))
                if content is not None:
                    it.data = {
                        "base": content.model_dump(mode="json"),
                        "pdf": pdf,
                        "sample": src != "Upload a PDF",
                        "rev": it.data.get("rev", 0) + 1,
                    }
                    it.data["current"] = it.data["base"]
                    it.status, it.source = "draft", "sample" if smp else "AI"
                    audit("syllabus.extract", key, f"{len(content.units)} units ({it.source})")
                    st.rerun()
        if it.status != "empty":
            base = SyllabusContent.model_validate(it.data["base"])
            editable = faculty_can_edit(key)
            rev = it.data.get("rev", 0)
            with st.container(horizontal=True):
                st.metric("Course", f"{base.course_code or '?'}")
                st.metric("Units", len(base.units))
                st.metric("Printed hours", f"{base.printed_total_hours or '?'}")
            st.markdown(f"**{base.course_title or ''}**")
            topics = st.data_editor(
                pd.DataFrame(
                    [{"Unit": u.number, "Unit title": u.title, "Topic": t.title, "Hours": t.hours}
                     for u in base.units for t in u.topics]
                ),
                key=f"syl_topics_{rev}", disabled=not editable, hide_index=True,
                num_rows="dynamic" if editable else "fixed",
            )  # fmt: skip
            cos = st.data_editor(
                pd.DataFrame(
                    [{"Code": co.code, "Statement": co.statement} for co in base.course_outcomes]
                ),
                key=f"syl_cos_{rev}", disabled=not editable, hide_index=True,
                num_rows="dynamic" if editable else "fixed",
            )  # fmt: skip
            content = content_from_tables(topics, cos, base) if editable else base
            new = content.model_dump(mode="json")
            if new != it.data["current"]:
                it.data["current"] = new
                audit("syllabus.edit", key, "faculty edit; rules re-run")
            report = c.syllabus_report(content, it.data["pdf"], seed()["course_code"])
            show_report(report)
            approval_panel(key, report.passed)


# ---------------------------------------------------------------- 2. CO-PO
with tabs[1]:
    key = "co_po"
    it = items[key]
    st.subheader("CO–PO mapping", anchor=False)  # noqa: RUF001
    st.caption("AI suggests levels 0-3; faculty confirm; Python computes the averages.")
    if gate(key) and (content := need_syllabus()) is not None:
        status_line(key)
        outcomes = seed()["outcomes"]
        codes = [o["code"] for o in outcomes]
        ai, smp = ai_buttons(key, "Suggest with AI", 1, sample=is_sample_course())
        ask = live_ask() if ai else (sample_ask() if smp else None)
        if ask is not None:
            cells = run("Suggesting…", lambda: c.suggest_co_po(ask, content, outcomes))
            if cells is not None:
                it.data = {
                    "base": [x.model_dump() for x in cells],
                    "rev": it.data.get("rev", 0) + 1,
                }
                it.data["current"] = it.data["base"]
                it.status, it.source = "draft", "sample" if smp else "AI"
                audit("co_po.suggest", key, f"{len(cells)} cells kept ({it.source})")
                st.rerun()
        if it.status != "empty":
            editable = faculty_can_edit(key)
            level = {(x["co_code"], x["outcome_code"]): x["level"] for x in it.data["base"]}
            grid = st.data_editor(
                pd.DataFrame(
                    [{"CO": co.code} | {o: level.get((co.code, o)) for o in codes}
                     for co in content.course_outcomes]
                ),
                key=f"copo_{it.data.get('rev', 0)}", disabled=not editable, hide_index=True,
                column_config={
                    "CO": st.column_config.TextColumn(disabled=True),
                    **{o: st.column_config.NumberColumn(o, min_value=0, max_value=3, step=1)
                       for o in codes},
                },
            )  # fmt: skip
            cells = [
                CoPoCell(
                    co_code=r["CO"],
                    outcome_code=o,
                    level=None if pd.isna(r[o]) else int(r[o]),
                    set_by="faculty",
                )
                for r in grid.to_dict("records")
                for o in codes
            ]
            it.data["current"] = [x.model_dump() for x in cells]
            averages, report = c.co_po_check(cells, content, outcomes)
            st.markdown("**Averages per PO/PSO (mean of non-zero levels, computed in code)**")
            st.dataframe(pd.DataFrame([{o: averages.get(o) for o in codes}]), hide_index=True)
            show_report(report)
            if role() != "IQAC" or it.status == "confirmed":
                st.download_button(
                    "Download CO–PO (.docx)",  # noqa: RUF001
                    c.co_po_docx(content, cells, codes, averages),
                    file_name="TST101_co_po_demo.docx", icon=":material/download:",
                )  # fmt: skip
            approval_panel(key, report.passed)


# ---------------------------------------------------------------- 3. lesson plan
with tabs[2]:
    key = "lesson_plan"
    it = items[key]
    st.subheader("Lesson plan", anchor=False)
    st.caption(
        "Python places every topic on the academic calendar; the AI writes objective, method "
        "and activity per session, one unit per call."
    )
    if gate(key) and (content := need_syllabus()) is not None:
        status_line(key)
        allocation = c.allocate_plan(content, seed())
        s = allocation.summary
        with st.container(horizontal=True):
            st.metric("Sessions", len(allocation.sessions))
            st.metric("Teaching", s.teaching_sessions)
            st.metric("Buffer/revision", s.buffer_sessions)
            st.metric("From", str(s.first_date))
            st.metric("To", str(s.last_date))
        methods = seed()["methods"]
        drafts: dict[str, dict[str, Any]] = it.data.setdefault("base", {})
        if faculty_can_edit(key):
            units = c.unit_refs(content)
            u = st.selectbox(
                "Unit to draft", range(len(units)),
                format_func=lambda i: f"Unit {units[i].number}: {units[i].title}",
            )  # fmt: skip
            ai, smp = ai_buttons(key, f"Draft unit {u + 1} with AI", 1, sample=is_sample_course())
            if smp:
                st.caption("The sample fills every unit.")
            if ai and (ask := live_ask()) is not None:
                got = run("Drafting…", lambda: c.draft_unit(ask, content, allocation, u, methods))
                if got is not None:
                    it.data["base"] = it.data.get("current", drafts) | got
                    it.data["rev"] = it.data.get("rev", 0) + 1
                    it.status, it.source = "draft", "AI"
                    audit("lesson_plan.draft_unit", key, f"unit {u + 1}: {len(got)} sessions")
                    st.rerun()
            if smp:
                ask = sample_ask()
                for i in range(len(units)):
                    got = run("Loading…", lambda i=i: c.draft_unit(ask, content, allocation, i,
                                                                  methods))  # fmt: skip
                    drafts |= got or {}
                it.data["rev"] = it.data.get("rev", 0) + 1
                it.status, it.source = "draft", "sample"
                audit("lesson_plan.sample", key, f"{len(drafts)} sessions")
                st.rerun()
        if it.status != "empty":
            editable = faculty_can_edit(key)
            sessions = c.plan_sessions(allocation, content, drafts)
            edited = st.data_editor(
                pd.DataFrame(
                    [{"#": x.session_no, "Date": str(x.date), "Topic": x.title,
                      "Objective": x.objective or "", "Method": x.method,
                      "Activity": x.activity or "", "COs": ", ".join(x.co_codes),
                      "References": "; ".join(x.references)} for x in sessions]
                ),
                key=f"plan_{it.data.get('rev', 0)}", hide_index=True, disabled=not editable,
                column_config={
                    "#": st.column_config.NumberColumn(disabled=True),
                    "Date": st.column_config.TextColumn(disabled=True),
                    "Topic": st.column_config.TextColumn(disabled=True),
                    "Method": st.column_config.SelectboxColumn(options=methods),
                },
                height=420,
            )  # fmt: skip
            current = {
                str(r["#"]): {
                    "objective": r["Objective"] or None, "method": r["Method"] or None,
                    "activity": r["Activity"] or None,
                    "co_codes": [x.strip() for x in str(r["COs"] or "").split(",") if x.strip()],
                    "references": [x.strip() for x in str(r["References"] or "").split(";")
                                   if x.strip()],
                }
                for r in edited.to_dict("records")
            }  # fmt: skip
            report = c.plan_report(allocation, content, current, methods)
            show_report(report)
            st.download_button(
                "Download lesson plan (.docx)",
                c.lesson_plan_docx(content, c.plan_sessions(allocation, content, current),
                                   it.status, it.version),
                file_name="TST101_lesson_plan_demo.docx", icon=":material/download:",
            )  # fmt: skip
            it.data["current"] = current
            approval_panel(key, report.passed)


# ---------------------------------------------------------------- 4. question paper (sealed)
def log_download(item_key: str) -> None:
    audit("paper.download" if item_key == "question_paper" else "download", item_key,
          f"v{items[item_key].version}, watermarked")  # fmt: skip


with tabs[3]:
    key = "question_paper"
    it = items[key]
    st.subheader("Question paper (sealed)", anchor=False)
    st.caption(
        "Python plans every question (part, marks, unit, CO, Bloom's level) from the blueprint; "
        "the AI writes the text; a second AI call tags each question blind; code checks totals, "
        "Bloom's mix and coverage."
    )
    if gate(key) and (content := need_syllabus()) is not None:
        status_line(key)
        ctx = c.paper_context(content, seed())
        with st.expander("Blueprint and slot plan (decided in code)"):
            st.caption(seed()["blueprint"]["name"])
            st.dataframe(
                pd.DataFrame(ctx["slots"])[["id", "part", "marks", "unit_number", "co_code",
                                           "bloom_level"]],
                hide_index=True,
            )  # fmt: skip
        questions: dict[str, dict[str, Any]] = it.data.get("base", {})
        ai, smp = ai_buttons(key, "Draft paper with AI", 2, sample=is_sample_course())
        ask = live_ask() if ai else (sample_ask() if smp else None)
        if ask is not None:
            got = run("Drafting the paper…", lambda: c.draft_paper(ask, ctx, {}))
            if got is not None:
                it.data = {"base": got, "rev": it.data.get("rev", 0) + 1, "round": 0}
                it.status, it.source = "draft", "sample" if smp else "AI"
                audit("paper.draft", key, f"{len(got)} questions ({it.source})")  # no text
                st.rerun()
        if it.status != "empty":
            editable = faculty_can_edit(key)
            edited = st.data_editor(
                pd.DataFrame(
                    [{"Slot": sid, "Question": q["text"], "Marks": q["marks"], "Unit":
                      q["unit_number"], "CO": q["co_code"], "Bloom (plan)": q["bloom_level"],
                      "Bloom (blind tag)": q.get("tagged_bloom") or ""}
                     for sid, q in questions.items()]
                ),
                key=f"paper_{it.data.get('rev', 0)}", hide_index=True, disabled=not editable,
                column_config={k: st.column_config.Column(disabled=True) for k in
                               ("Slot", "Marks", "Unit", "CO", "Bloom (plan)",
                                "Bloom (blind tag)")},
            )  # fmt: skip
            current = {}
            for r in edited.to_dict("records"):
                q = dict(questions[r["Slot"]])
                if r["Question"] != q["text"]:  # an edited text needs a fresh blind tag
                    q |= {"text": str(r["Question"]), "tagged_bloom": None, "tagged_co": None}
                current[r["Slot"]] = q
            report, redo, notes = c.review_paper(ctx, current)
            show_report(report)
            if redo and editable:
                st.caption(f"Slots to ask again: {', '.join(redo)}")
                if st.button("Re-ask these slots (2 AI calls)", disabled=remaining() < 2):
                    ask = live_ask()
                    rnd = it.data.get("round", 0) + 1
                    got = run("Re-asking…", lambda: ask and c.draft_paper(
                        ask, ctx, current, redo, notes, round_no=rnd))  # fmt: skip
                    if got:
                        it.data |= {"base": got, "rev": it.data.get("rev", 0) + 1,
                                    "round": rnd}  # fmt: skip
                        audit("paper.repair", key, f"{len(redo)} slots asked again")
                        st.rerun()
            st.download_button(
                "Download paper (.docx, watermarked)",
                c.question_paper_docx(ctx, current, f"{c.USERS[role()]} ({role()})"),
                file_name="TST101_question_paper_demo.docx", icon=":material/download:",
                on_click=log_download, args=(key,),
            )  # fmt: skip
            it.data["current"] = current
            approval_panel(key, report.passed)


# ---------------------------------------------------------------- 5. lecture + quiz
with tabs[4]:
    key = "lecture"
    it = items[key]
    st.subheader("Lecture notes, slide outline and quiz", anchor=False)
    st.caption(
        "Drafted only from passages retrieved from the course PDF; every section and quiz "
        "answer must cite them, and code checks that the answers are in the cited text."
    )
    if gate(key) and (content := need_syllabus()) is not None:
        status_line(key)
        units = c.unit_refs(content)
        if faculty_can_edit(key):
            src = st.segmented_control(
                "Course PDF", ["Sample TST101 lecture notes", "Upload a PDF"],
                default="Sample TST101 lecture notes", key="lec_src", required=True,
            )  # fmt: skip
            notes_pdf = sample_pdf("notes")
            if src == "Upload a PDF":
                up = st.file_uploader("Course PDF (synthetic only, max 2 MB)", type=["pdf"],
                                      key="lec_up")  # fmt: skip
                notes_pdf = up.getvalue() if up else b""
            u = st.selectbox(
                "Unit", range(len(units)), key="lec_unit",
                format_func=lambda i: f"Unit {units[i].number}: {units[i].title}",
            )  # fmt: skip
            topic = st.selectbox("Topic", [t.title for t in units[u].topics], key="lec_topic")
            is_sample = (src != "Upload a PDF" and is_sample_course() and u == 0
                         and topic == units[0].topics[0].title)  # fmt: skip
            ai, smp = ai_buttons(key, "Draft with AI", 1, sample=is_sample)
            if not is_sample:
                st.caption("The stored sample covers unit 1, first topic, sample notes.")
            ask = live_ask() if ai and notes_pdf else (sample_ask() if smp else None)
            if ask is not None:

                def work(ask: c.Ask = ask) -> Any:
                    chunks = c.notes_chunks(notes_pdf)
                    sources = c.retrieve(chunks, f"{topic} {units[u].title}", "Course PDF")
                    material = c.draft_lecture(ask, content, u, topic, sources)
                    rep = c.lecture_report(material, sources)
                    if not rep.passed and smp:  # the stored sample includes its repair round
                        notes = [i.message for i in rep.errors]
                        material = c.draft_lecture(ask, content, u, topic, sources, notes, 1)
                    return material, sources

                got = run("Retrieving and drafting…", work)
                if got is not None:
                    it.data = {
                        "material": got[0].model_dump(mode="json"),
                        "sources": got[1],
                        "topic": topic,
                        "unit": u,
                        "rev": it.data.get("rev", 0) + 1,
                    }
                    it.status, it.source = "draft", "sample" if smp else "AI"
                    audit("lecture.draft", key, f"{len(got[1])} passages retrieved ({it.source})")
                    st.rerun()
        if it.status != "empty":
            material = LectureMaterialV1.model_validate(it.data["material"])
            sources = it.data["sources"]
            report = c.lecture_report(material, sources)
            st.markdown(f"**{it.data['topic']}**")
            with st.expander(f"Retrieved passages ({len(sources)})"):
                for s_ in sources:
                    st.caption(f"[{s_['key']}] page {s_['page']}")
                    st.text(s_["text"][:600])
            for sec in material.notes:
                st.markdown(f"#### {sec.heading}")
                st.write(sec.body)
                st.caption("Sources: " + ", ".join(sec.cites))
            with st.expander(f"Slide outline ({len(material.slides)} slides)"):
                for n, sl in enumerate(material.slides, start=1):
                    st.markdown(f"**{n}. {sl.title}**\n" + "\n".join(f"- {b}" for b in sl.bullets))
            st.markdown(f"#### Quiz ({len(material.quiz)} questions)")
            st.dataframe(
                pd.DataFrame(
                    [{"#": n, "Question": q.question, "Options": " | ".join(q.options),
                      "Answer": q.options[q.answer_index] if 0 <= q.answer_index < len(q.options)
                      else "?", "Cites": ", ".join(q.cites)}
                     for n, q in enumerate(material.quiz, start=1)]
                ),
                hide_index=True,
            )  # fmt: skip
            show_report(report)
            if (
                report.errors
                and faculty_can_edit(key)
                and st.button("Fix with AI (1 AI call)", disabled=remaining() < 1)
                and (ask := live_ask()) is not None
            ):
                notes = [i.message for i in report.errors]
                att = it.data.get("attempt", 0) + 1
                got = run(
                    "Redrafting…",
                    lambda: c.draft_lecture(
                        ask, content, it.data["unit"], it.data["topic"], sources, notes, att
                    ),
                )
                if got:
                    it.data |= {"material": got.model_dump(mode="json"), "attempt": att}
                    audit("lecture.repair", key, f"{len(notes)} issues sent back")
                    st.rerun()
            title = f"{content.course_code} {it.data['topic']}"
            with st.container(horizontal=True):
                st.download_button(
                    "Notes, slides and quiz (.docx)",
                    c.lecture_docx(title, material, sources, answers=False),
                    file_name="TST101_lecture_demo.docx", icon=":material/download:",
                )  # fmt: skip
                st.download_button(
                    "Answer key (.docx)", c.lecture_docx(title, material, sources, answers=True),
                    file_name="TST101_answer_key_demo.docx", icon=":material/key:",
                )  # fmt: skip
            approval_panel(key, report.passed)


# ---------------------------------------------------------------- 6. resources
with tabs[5]:
    key = "resources"
    it = items[key]
    st.subheader("Course resources", anchor=False)
    st.caption(
        "Free Wikipedia articles per unit, filtered by rules, every link checked by the "
        "SSRF-guarded checker, ranked by AI; Python picks 3-6 per unit with at least one text."
    )
    if gate(key) and (content := need_syllabus()) is not None:
        status_line(key)
        units = c.unit_refs(content)
        res: list[dict[str, Any]] = it.data.setdefault("base", [])
        if faculty_can_edit(key):
            u = st.selectbox(
                "Unit", range(len(units)), key="res_unit",
                format_func=lambda i: f"Unit {units[i].number}: {units[i].title}",
            )  # fmt: skip
            ai, smp = ai_buttons(key, f"Find and rank for unit {u + 1}", 1,
                                 sample=is_sample_course())  # fmt: skip
            if smp:
                st.caption("The sample fills every unit (links are re-checked live).")

            def curate(
                ask: c.Ask, i: int, stored: list[dict[str, Any]] | None, others: list[Any]
            ) -> Any:
                cands = stored if stored is not None else c.gather_candidates(units[i])
                taken = {c.dedupe_key(r["url"]) for r in others if r["unit_index"] != i}
                picked = c.rank_unit(ask, content, i, cands, taken)
                for p, status in zip(picked, c.check_links([p["url"] for p in picked]),
                                     strict=True):  # fmt: skip
                    p["link_status"] = status
                return picked

            if ai and (ask := live_ask()) is not None:
                got = run(
                    "Searching, checking links, ranking…",
                    lambda: curate(ask, u, None, it.data.get("current", res)),
                )
                if got is not None:
                    res[:] = [r for r in it.data.get("current", res) if r["unit_index"] != u] + got
                    it.data["rev"] = it.data.get("rev", 0) + 1
                    it.status, it.source = "draft", "AI"
                    audit("resources.search", key, f"unit {u + 1}: {len(got)} picked")
                    st.rerun()
            if smp:
                stored = cached().get("candidates", {})
                out: list[dict[str, Any]] = []
                for i in range(len(units)):
                    got = run(
                        "Loading and checking links…",
                        lambda i=i, out=out: curate(
                            sample_ask(), i, stored.get(f"unit-{i}", []), out
                        ),
                    )
                    out += got or []
                res[:] = out
                it.data["rev"] = it.data.get("rev", 0) + 1
                it.status, it.source = "draft", "sample"
                audit("resources.sample", key, f"{len(out)} resources")
                st.rerun()
            with st.expander("Add a link yourself (checked by the SSRF guard)"):
                with st.form("add_link", clear_on_submit=True):
                    url = st.text_input("URL", placeholder="https://…")
                    title = st.text_input("Title")
                    typ = st.selectbox("Type", [t.value for t in c.ResourceType])
                    go = st.form_submit_button("Check and add")
                if go and url.strip():
                    status = run("Checking the link…", lambda: c.check_links([url.strip()])[0])
                    if status:
                        res.append({"unit_index": u, "url": url.strip()[:500],
                                    "title": (title or url)[:200], "type": typ,
                                    "source": "faculty", "link_status": status, "score": None,
                                    "reason": "added by faculty"})  # fmt: skip
                        it.data["rev"] = it.data.get("rev", 0) + 1
                        if it.status == "empty":
                            it.status, it.source = "draft", "faculty"
                        audit("resources.add_link", key, f"link status {status}")
                        st.rerun()
        if it.status != "empty":
            editable = faculty_can_edit(key)
            edited = st.data_editor(
                pd.DataFrame(
                    [{"Keep": True, "Unit": r["unit_index"] + 1, "Title": r["title"],
                      "Type": r["type"], "Link": r["url"], "Link check": r.get("link_status"),
                      "AI score": r.get("score"), "Why": r.get("reason", "")} for r in res]
                ),
                key=f"res_{it.data.get('rev', 0)}", hide_index=True, disabled=not editable,
                column_config={
                    "Keep": st.column_config.CheckboxColumn(),
                    "Link": st.column_config.LinkColumn(),
                    **{k: st.column_config.Column(disabled=True) for k in
                       ("Unit", "Title", "Type", "Link check", "AI score", "Why")},
                },
            )  # fmt: skip
            kept = [r for r, row in zip(res, edited.to_dict("records"), strict=True) if row["Keep"]]
            it.data["current"] = kept
            report = c.resources_report(kept, len(units))
            show_report(report)
            st.download_button(
                "Download resource list (.docx)", c.resources_docx(content, kept),
                file_name="TST101_resources_demo.docx", icon=":material/download:",
            )  # fmt: skip
            approval_panel(key, report.passed)


# ---------------------------------------------------------------- 7. audit log
with tabs[6]:
    st.subheader("Audit log", anchor=False)
    st.caption(
        "Every action and AI call in this session. Ids, counts and statuses only: no document "
        "text, and never question paper text."
    )
    if ss["audit"]:
        st.dataframe(pd.DataFrame(ss["audit"][::-1]), hide_index=True)
    else:
        st.info("Nothing yet.")
    st.markdown("**AI calls** (prompt name and version, model, tokens; never the prompt text)")
    if ss["calls"]:
        st.dataframe(pd.DataFrame(ss["calls"][::-1]), hide_index=True)
    else:
        st.caption("No live AI calls yet (sample results do not call the AI).")
