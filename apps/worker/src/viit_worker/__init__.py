"""Background worker: Procrastinate jobs that run LangGraph workflows.

All long-running and AI work happens here, never in an API request.
"""
