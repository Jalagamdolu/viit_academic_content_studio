# 0005. The sealed question-paper lane

- Status: Accepted
- Date: 2026-11-27

## Context
Question papers are confidential until the exam. A leak through a log line, a trace, a shared Drive folder or an email attachment would be serious.

## Decision
Question papers and blueprints live only in the `exam` schema and a private `sealed-papers` bucket. Downloads are watermarked and recorded in a download log. Paper text never goes to Drive, email, WhatsApp, logs, Sentry or LangSmith; LLM calls for papers run in sealed mode (metadata logged, text not). IQAC has no access to the exam lane.

## Consequences
- Debugging paper generation relies on ids, counts and validation results, not text.
- Evals for Module 2 use synthetic papers only.
- Sentry and logging must scrub request bodies on exam routes.
