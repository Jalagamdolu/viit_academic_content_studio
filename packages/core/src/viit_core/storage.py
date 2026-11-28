"""Supabase Storage access (private buckets only), for the API and the worker.

Uses a server-side Storage key (`SUPABASE_STORAGE_KEY`, a Supabase secret key). That key
is used for Storage HTTP calls only, never for the database: the API still connects as
`api_app` and the worker as `worker_app` (ADR 0007). Browsers never get Storage access;
they receive short-lived signed URLs from the API, owner only.

Two lanes:
- course files bucket: syllabi, approved lesson plans, course files, notes.
- sealed papers bucket: question papers only (Module 2); watermark + download log, never Drive.
"""

from __future__ import annotations

from typing import Protocol
from urllib.parse import quote

import httpx


class StorageError(RuntimeError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"storage error {status}: {message}")
        self.status = status


class Storage(Protocol):
    async def upload(self, bucket: str, path: str, data: bytes, content_type: str) -> None: ...
    async def download(self, bucket: str, path: str) -> bytes: ...
    async def signed_url(self, bucket: str, path: str, expires_in: int) -> str: ...
    async def delete(self, bucket: str, path: str) -> None: ...


class SupabaseStorage:
    """Minimal Storage REST client (upload, download, sign, delete)."""

    def __init__(
        self,
        base_url: str,
        key: str,
        *,
        public_url: str = "",
        timeout_s: float = 60.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not base_url or not key:
            raise ValueError("SUPABASE_URL and SUPABASE_STORAGE_KEY are required for Storage")
        self._api = base_url.rstrip("/") + "/storage/v1"
        self._public_api = (public_url or base_url).rstrip("/") + "/storage/v1"
        self._headers = {"apikey": key, "Authorization": f"Bearer {key}"}
        self._timeout = timeout_s
        self._transport = transport

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            headers=self._headers, timeout=self._timeout, transport=self._transport
        )

    @staticmethod
    def _object(bucket: str, path: str) -> str:
        return f"{quote(bucket)}/{quote(path)}"

    @staticmethod
    def _raise_for(response: httpx.Response) -> None:
        if response.status_code >= 400:
            try:
                message = str(response.json().get("message", ""))
            except ValueError:
                message = ""
            raise StorageError(response.status_code, message or response.reason_phrase)

    async def upload(self, bucket: str, path: str, data: bytes, content_type: str) -> None:
        async with self._client() as client:
            response = await client.post(
                f"{self._api}/object/{self._object(bucket, path)}",
                content=data,
                headers={"Content-Type": content_type, "x-upsert": "false"},
            )
        self._raise_for(response)

    async def download(self, bucket: str, path: str) -> bytes:
        async with self._client() as client:
            response = await client.get(f"{self._api}/object/{self._object(bucket, path)}")
        self._raise_for(response)
        return response.content

    async def signed_url(self, bucket: str, path: str, expires_in: int) -> str:
        async with self._client() as client:
            response = await client.post(
                f"{self._api}/object/sign/{self._object(bucket, path)}",
                json={"expiresIn": expires_in},
            )
        self._raise_for(response)
        signed = str(response.json()["signedURL"])  # "/object/sign/<bucket>/<path>?token=..."
        return self._public_api + signed

    async def delete(self, bucket: str, path: str) -> None:
        async with self._client() as client:
            response = await client.request(
                "DELETE", f"{self._api}/object/{quote(bucket)}", json={"prefixes": [path]}
            )
        self._raise_for(response)


class InMemoryStorage:
    """Test double with the same interface."""

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], tuple[bytes, str]] = {}

    async def upload(self, bucket: str, path: str, data: bytes, content_type: str) -> None:
        if (bucket, path) in self.objects:
            raise StorageError(409, "exists")
        self.objects[(bucket, path)] = (data, content_type)

    async def download(self, bucket: str, path: str) -> bytes:
        if (bucket, path) not in self.objects:
            raise StorageError(404, "not found")
        return self.objects[(bucket, path)][0]

    async def signed_url(self, bucket: str, path: str, expires_in: int) -> str:
        if (bucket, path) not in self.objects:
            raise StorageError(404, "not found")
        return f"https://storage.test/{bucket}/{path}?expires_in={expires_in}&token=fake"

    async def delete(self, bucket: str, path: str) -> None:
        self.objects.pop((bucket, path), None)
