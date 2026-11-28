"""Original filenames, safely, in any language.

Clients send the name in an RFC 6266 / RFC 5987 header:
    Content-Disposition: attachment; filename*=UTF-8''%E0%B0%B8%E0%B0%BF...%E0%B1%8D.pdf
The name is decoded as UTF-8, NFC-normalised and cleaned: control characters, path
separators and characters Windows forbids are removed; letters and marks of every script
(Telugu, Hindi, ...) are kept. It is only ever displayed; storage paths are random.
"""

from __future__ import annotations

import re
import unicodedata
from urllib.parse import unquote

MAX_LENGTH = 200
_EXT_VALUE = re.compile(r"filename\*\s*=\s*([A-Za-z0-9_-]+)'[^']*'([^;]+)", re.IGNORECASE)
_PLAIN = re.compile(r'filename\s*=\s*"?([^";]+)"?', re.IGNORECASE)
_FORBIDDEN = set('<>:"/\\|?*')


def filename_from_content_disposition(header: str | None) -> str | None:
    """Return the decoded filename, or None if absent or undecodable."""
    if not header:
        return None
    match = _EXT_VALUE.search(header)
    if match:
        charset, value = match.group(1).lower(), match.group(2).strip()
        if charset not in ("utf-8", "utf8"):
            return None
        try:
            return unquote(value, encoding="utf-8", errors="strict")
        except UnicodeDecodeError:
            return None
    plain = _PLAIN.search(header)
    if plain and plain.group(1).isascii():
        return plain.group(1)
    return None


def clean_filename(name: str | None, default: str) -> str:
    """A display-safe filename (keeps every script; drops anything path- or control-like)."""
    if not name:
        return default
    name = unicodedata.normalize("NFC", name).replace("\\", "/").split("/")[-1]
    kept = [
        " " if unicodedata.category(ch).startswith("Z") else ch
        for ch in name
        if not unicodedata.category(ch).startswith("C") and ch not in _FORBIDDEN
    ]
    cleaned = re.sub(r"\s+", " ", "".join(kept)).strip(" .")
    return cleaned[:MAX_LENGTH] or default


def content_disposition(filename: str, *, inline: bool = False) -> str:
    """Header value for sending a file back (ASCII fallback + RFC 5987 UTF-8 form)."""
    from urllib.parse import quote

    ascii_name = filename.encode("ascii", "replace").decode().replace("?", "_").replace('"', "")
    disposition = "inline" if inline else "attachment"
    return f"{disposition}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename, safe='')}"
