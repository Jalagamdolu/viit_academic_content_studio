-- Which provider answered each AI call (Groq is a dev-only last rung of a chain; its chain
-- entries keep the "groq:" prefix in ops.llm_calls.model).
alter table ops.llm_calls
  add column provider text generated always as
    (case when model like 'groq:%' then 'groq' else 'gemini' end) stored;
