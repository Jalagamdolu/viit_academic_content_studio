"""Job status for long-running work queued to the worker.

Placeholder: no endpoints yet. Every endpoint must call authorize().
"""

from fastapi import APIRouter

router = APIRouter(prefix="/jobs", tags=["jobs"])
