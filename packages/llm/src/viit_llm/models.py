"""What each Gemini model supports (thinking levels), from Google's docs.

Thinking is controlled with `thinking_level` on Gemini 3.x Flash models
(https://ai.google.dev/gemini-api/docs/thinking, read 2026-11-28):
  gemini-3.8-flash: low, medium, high (default medium; `minimal` is NOT supported)
  gemini-3.6-flash: minimal, low, medium, high (default medium)
  gemini-3.5-flash-lite, gemini-3.1-flash-lite: minimal, low, medium, high (default minimal)
  (aistudio.google.com/docs/thinking, read 2026-11-30)
Re-check when adding a model. An unsupported level is mapped to the nearest supported
level at or above it, so a task configured as `minimal` still works on 3.8 (as `low`).
"""

from __future__ import annotations

LEVELS = ("minimal", "low", "medium", "high")

THINKING_LEVELS: dict[str, tuple[str, ...]] = {
    "gemini-3.8-flash": ("low", "medium", "high"),
    "gemini-3.6-flash": ("minimal", "low", "medium", "high"),
    "gemini-3.5-flash-lite": LEVELS,
    "gemini-3.1-flash-lite": LEVELS,
    "fake-model": LEVELS,
}


def resolve_thinking_level(model: str, level: str | None) -> str | None:
    """The level to send for `model` (None = the model's default)."""
    if level is None or level == "":
        return None
    if level not in LEVELS:
        raise ValueError(f"unknown thinking level {level!r}; use one of {LEVELS}")
    supported = THINKING_LEVELS.get(model)
    if supported is None or level in supported:
        return level
    for candidate in LEVELS[LEVELS.index(level) :]:
        if candidate in supported:
            return candidate
    return supported[-1]
