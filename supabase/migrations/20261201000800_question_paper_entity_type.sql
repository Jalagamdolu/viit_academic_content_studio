-- Module 2: question papers use the same approval state machine (own migration: a new
-- enum value cannot be used in the transaction that adds it).
alter type app.entity_type add value if not exists 'question_paper';
