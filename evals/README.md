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
  datasets/<task>/        # synthetic inputs + expected outputs (JSON/PDF)
  run_eval.py             # entry point (placeholder)
```

Each dataset targets one prompt version (e.g. `syllabus_extraction/v1`). Results are
compared per prompt version before a new version ships (ADR 0006).
