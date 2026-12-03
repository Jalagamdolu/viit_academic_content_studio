"""Make the demo's modules (demo_core, demo_paths) importable from its tests."""

import sys
from pathlib import Path

DEMO = Path(__file__).resolve().parents[1]
if str(DEMO) not in sys.path:
    sys.path.insert(0, str(DEMO))
