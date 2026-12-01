-- Remove YouTube as a resource source (college decision, Dec 2026: no videos needed).
-- The "video" type stays for manual links and NPTEL catalogue rows.
-- No YouTube key was ever configured, so no rows are expected; any that exist keep their URL
-- as a faculty link and lose the YouTube API metadata (which the API terms required us to
-- refresh or delete anyway).

update app.resource_items
set source = 'faculty',
    source_title = null,
    source_description = null,
    source_author = null,
    source_published = null,
    duration_s = null,
    licence = null,
    metadata_refreshed_at = null
where source = 'youtube';

drop index if exists app.resource_items_youtube_refresh_idx;

alter table app.resource_items drop constraint resource_items_source_check;
alter table app.resource_items add constraint resource_items_source_check
  check (source in ('openalex', 'wikipedia', 'arxiv', 'openlibrary', 'catalogue', 'faculty'));

-- the daily refresh job is gone from the worker; drop its schedule row if Procrastinate made one
delete from procrastinate.procrastinate_periodic_defers
where task_name like '%refresh_youtube_metadata';
