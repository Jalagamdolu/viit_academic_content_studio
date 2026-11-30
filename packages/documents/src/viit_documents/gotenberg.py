"""Gotenberg client: DOCX -> PDF on the internal Docker network only.

The Gotenberg container (infra/gotenberg) has no published port, sits on an internal-only
network, requires basic auth, and exposes only the LibreOffice conversion route (Chromium,
webhooks and downloads from URLs are disabled). See docs/documents.md.
"""

from __future__ import annotations

from typing import Protocol

import httpx


class ConversionError(RuntimeError):
    pass


class DocxConverter(Protocol):
    async def docx_to_pdf(self, data: bytes) -> bytes: ...


class GotenbergClient:
    def __init__(
        self,
        base_url: str,
        *,
        username: str = "",
        password: str = "",
        timeout_s: float = 120.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._url = base_url.rstrip("/") + "/forms/libreoffice/convert"
        self._auth = httpx.BasicAuth(username, password) if username else None
        self._timeout = timeout_s
        self._transport = transport

    async def docx_to_pdf(self, data: bytes) -> bytes:
        async with httpx.AsyncClient(
            timeout=self._timeout, transport=self._transport, auth=self._auth
        ) as client:
            try:
                response = await client.post(
                    self._url,
                    files={"files": ("document.docx", data, "application/octet-stream")},
                )
            except httpx.HTTPError as exc:
                raise ConversionError(f"gotenberg unreachable: {type(exc).__name__}") from exc
        if response.status_code != 200 or not response.content.startswith(b"%PDF-"):
            raise ConversionError(f"gotenberg returned {response.status_code}")
        return response.content
