"""The Procrastinate app for the worker.

Queue tables live in the `procrastinate` schema and are created by supabase/migrations
only (docs/database-migrations.md). Tasks are registered under the `viit:` namespace;
the API defers them through SQL functions such as app.enqueue_syllabus_extract().
"""

from __future__ import annotations

import procrastinate
from viit_core.db import assert_safe_conninfo

from viit_worker.tasks.materials import bp as material_tasks
from viit_worker.tasks.module1 import bp as module1_tasks
from viit_worker.tasks.outputs import bp as output_tasks
from viit_worker.tasks.papers import bp as paper_tasks
from viit_worker.tasks.resources import bp as resource_tasks
from viit_worker.tasks.syllabus import bp as syllabus_tasks

PROCRASTINATE_SEARCH_PATH = "procrastinate"
TASK_NAMESPACE = "viit"


def build_app(database_url: str) -> procrastinate.App:
    """Build the Procrastinate app. Refuses privileged roles (connect as worker_app)."""
    assert_safe_conninfo(database_url)
    connector = procrastinate.PsycopgConnector(
        conninfo=database_url,
        kwargs={"options": f"-c search_path={PROCRASTINATE_SEARCH_PATH}"},
    )
    app = procrastinate.App(connector=connector)
    app.add_tasks_from(syllabus_tasks, namespace=TASK_NAMESPACE)
    app.add_tasks_from(module1_tasks, namespace=TASK_NAMESPACE)
    app.add_tasks_from(output_tasks, namespace=TASK_NAMESPACE)
    app.add_tasks_from(paper_tasks, namespace=TASK_NAMESPACE)
    app.add_tasks_from(resource_tasks, namespace=TASK_NAMESPACE)
    app.add_tasks_from(material_tasks, namespace=TASK_NAMESPACE)
    return app
