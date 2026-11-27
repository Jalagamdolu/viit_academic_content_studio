"""Shared building blocks for the API and the worker.

Settings, structured logging, the database connection helpers (including the
per-transaction role/claims helper that makes RLS a backstop) and storage access.
Nothing in here knows about lesson plans, papers, notes or resources.
"""

__version__ = "0.1.0"
