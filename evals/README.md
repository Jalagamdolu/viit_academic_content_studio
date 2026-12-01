# Evals

LangSmith evaluation scripts and test datasets for the prompts in
`packages/llm/src/viit_llm/prompts/`.

## Data rules (strict)
- **Synthetic or non-confidential data only.**
- **Never real question papers**, real blueprints for upcoming exams, or student data.
- Syllabus samples must be public documents or synthetic.
- LangSmith is used for evals on this test data only; production tracing stays off.

## Layout
```
evals/
  datasets/syllabus_extraction/
    make_dataset.py       # builds the synthetic syllabi (HTML -> PDF via Gotenberg) + labels
    syn_ds/               # clean: topic hours + printed total (rules pass); also syllabus.docx
    syn_dbms/             # hours per unit only (faculty must fill topic hours)
    syn_signals/          # no printed total + an injected instruction the model must ignore
  run_eval.py             # compares extraction with labels.json and prints a report
```

```
uv run python evals/run_eval.py --fake     # pipeline self-check, no API key
uv run python evals/run_eval.py            # real Gemini (GEMINI_API_KEY), ~3 calls
uv run python evals/run_eval.py --langsmith  # optional upload (needs `langsmith`, not installed)
```

## One eval per module (gated: never in CI)
| Module | Script | Prompt(s) | Data |
|---|---|---|---|
| 1 Lesson plan | `run_lesson_plan_eval.py` | `lesson_plan_unit/v1` | synthetic syllabi + term |
| 2 Question paper | `run_question_paper_eval.py` | `question_paper_part/v1`, `question_tag/v1` | seed CSV blueprint + synthetic bank; **metrics only** |
| 3 Lecture material | `run_materials_eval.py` | `lecture_material/v1` + embeddings | synthetic course text |
| 4 Resources | `run_resources_eval.py` | `resource_rank/v1` | fixed synthetic candidates (no network) |

Each takes `--fake` (scripted model, no key: a pipeline self-check) or, with
`RUN_LIVE_GEMINI=1` and `GEMINI_API_KEY`, calls the real chain from `.env`. `--langsmith`
(with `LANGSMITH_API_KEY`) uploads one example per case and an experiment of **metrics only**
(`evals/common.py`); no prompt or model text is sent and tracing stays off. Run from the repo
root: `uv run python evals/<script>.py --fake`.

Each dataset targets one prompt version (e.g. `syllabus_extraction/v1`). Results are
compared per prompt version before a new version ships (ADR 0006).
