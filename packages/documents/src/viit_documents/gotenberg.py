"""Gotenberg client: DOCX -> PDF on the internal Docker network only."""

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
        timeout_s: float = 120.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._url = base_url.rstrip("/") + "/forms/libreoffice/convert"
        self._timeout = timeout_s
        self._transport = transport

    async def docx_to_pdf(self, data: bytes) -> bytes:
        async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
            response = await client.post(
                self._url,
                files={"files": ("document.docx", data, "application/octet-stream")},
            )
        if response.status_code != 200 or not response.content.startswith(b"%PDF-"):
            raise ConversionError(f"gotenberg returned {response.status_code}")
        return response.content
