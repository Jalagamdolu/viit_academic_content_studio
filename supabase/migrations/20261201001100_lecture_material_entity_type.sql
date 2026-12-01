-- Module 3: lecture materials go through the same approvals (own migration: a new enum
-- value cannot be used in the transaction that adds it).
alter type app.entity_type add value if not exists 'lecture_material';
