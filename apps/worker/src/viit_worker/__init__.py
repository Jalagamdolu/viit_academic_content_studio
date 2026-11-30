"""Background worker: Procrastinate jobs that run LangGraph workflows.

All long-running and AI work happens here, never in an API request.
"""

import os

# LangGraph checkpoints: only deserialise known types (no arbitrary class revival).
os.environ.setdefault("LANGGRAPH_STRICT_MSGPACK", "true")
