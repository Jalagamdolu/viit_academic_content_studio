-- Course files go through the same approval state machine as lesson plans.
-- (Own migration: a new enum value cannot be used in the transaction that adds it.)
alter type app.entity_type add value if not exists 'course_file';
