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

Each dataset targets one prompt version (e.g. `syllabus_extraction/v1`). Results are
compared per prompt version before a new version ships (ADR 0006).
