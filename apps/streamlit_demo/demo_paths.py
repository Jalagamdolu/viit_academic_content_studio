"""Make the repo's own packages importable when the demo runs from a plain checkout
(Streamlit Community Cloud installs only requirements.txt, not the uv workspace)."""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
for _sub in ("packages/schemas", "packages/rules", "packages/llm", "packages/core", "apps/worker"):
    _src = str(REPO / _sub / "src")
    if _src not in sys.path:
        sys.path.insert(0, _src)
