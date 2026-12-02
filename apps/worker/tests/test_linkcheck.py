"""Guarded link checker: SSRF refusals (never fetched, stored as blocked) and normal checks."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid
from collections.abc import Callable
from typing import Any

import httpx
import psycopg
import pytest
from viit_core.db import create_pool
from viit_schemas.resources import LinkStatus
from viit_worker.resources.linkcheck import HostThrottle, LinkChecker, LinkCheckRun, is_public_ip
from viit_worker.resources.store import check_list_items

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

PUBLIC = "93.184.215.14"  # documentation-free public address used as a stand-in
DNS: dict[str, list[str]] = {
    "example.org": [PUBLIC],
    "www.example.org": [PUBLIC],
    "redirects-to-private.example.org": [PUBLIC],
    "redirects-to-private-name.example.org": [PUBLIC],
    "internal.example.org": ["192.168.1.10"],
    "evil.example.com": ["10.1.2.3"],
    "mixed.example.com": [PUBLIC, "127.0.0.1"],
    "cgnat.example.com": ["100.64.0.7"],
    "v6local.example.com": ["fd12:3456::1"],
    # what Docker's DNS would answer inside the compose network
    "gotenberg": ["172.18.0.5"],
    "db": ["172.18.0.3"],
}


async def fake_resolver(host: str, port: int) -> list[str]:
    if host not in DNS:
        raise OSError("NXDOMAIN")
    return DNS[host]


class Recorder:
    """Mock web: records every request that actually left the checker."""

    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        self.requests: list[httpx.Request] = []
        self._handler = handler

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._handler(request)


def checker(
    handler: Callable[[httpx.Request], httpx.Response], **kw: Any
) -> tuple[LinkChecker, Recorder]:
    rec = Recorder(handler)
    lc = LinkChecker(
        user_agent="VIIT-Content-Studio/0.1 (test)",
        resolver=fake_resolver,
        transport=httpx.MockTransport(rec),
        throttle=HostThrottle(0),
        check_robots=kw.pop("check_robots", False),
        **kw,
    )
    return lc, rec


def ok(_: httpx.Request) -> httpx.Response:
    return httpx.Response(200)


def run(lc: LinkChecker, url: str) -> Any:
    return asyncio.run(lc.check(url))


# ---------------------------------------------------------------- SSRF: refused, never fetched
@pytest.mark.parametrize(
    ("url", "why"),
    [
        ("http://gotenberg:3000/forms/libreoffice/convert", "port 3000"),
        ("http://gotenberg/", "internal host name"),
        ("http://db:5432/", "port 5432"),
        ("http://db/", "internal host name"),
        ("http://127.0.0.1/", "loopback"),
        ("http://169.254.169.254/latest/meta-data/", "link-local (cloud metadata)"),
        ("http://[::1]/", "IPv6 loopback"),
        ("http://[::ffff:127.0.0.1]/", "IPv4-mapped loopback"),
        ("http://[fe80::1]/", "IPv6 link-local"),
        ("http://[fd00::1]/", "IPv6 unique local"),
        ("http://10.0.0.1/", "private"),
        ("http://100.64.0.1/", "CGNAT"),
        ("http://224.0.0.1/", "multicast"),
        ("http://0.0.0.0/", "unspecified"),
        ("http://evil.example.com/", "DNS resolves to a private IP"),
        ("http://mixed.example.com/", "one of the DNS answers is loopback"),
        ("http://cgnat.example.com/", "DNS resolves to CGNAT"),
        ("http://v6local.example.com/", "DNS resolves to IPv6 ULA"),
        ("http://localhost/", "localhost"),
        ("http://printer.local/", ".local"),
        ("https://example.org:8443/", "port 8443"),
        ("ftp://example.org/file", "scheme"),
        ("file:///etc/passwd", "scheme"),
        ("https://user:secret@example.org/", "credentials in URL"),
    ],
)
def test_ssrf_targets_are_blocked_and_never_fetched(url: str, why: str) -> None:
    lc, rec = checker(ok)
    result = run(lc, url)
    assert result.status == LinkStatus.BLOCKED, (url, why, result)
    assert rec.requests == [], f"{why}: a request left the checker"


def test_public_url_redirecting_to_a_private_ip_is_blocked_at_the_hop() -> None:
    def web(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/"})

    lc, rec = checker(web)
    result = run(lc, "https://redirects-to-private.example.org/start")
    assert result.status == LinkStatus.BLOCKED and result.hops == 1
    assert [r.url.host for r in rec.requests] == [PUBLIC]  # only the public hop was sent


def test_redirect_to_a_name_that_resolves_private_is_blocked() -> None:
    def web(request: httpx.Request) -> httpx.Response:
        return httpx.Response(301, headers={"location": "http://internal.example.org/admin"})

    lc, rec = checker(web)
    result = run(lc, "https://redirects-to-private-name.example.org/")
    assert result.status == LinkStatus.BLOCKED
    assert len(rec.requests) == 1


def test_redirect_to_an_internal_service_port_is_blocked() -> None:
    def web(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "http://gotenberg:3000/health"})

    lc, rec = checker(web)
    assert run(lc, "https://example.org/").status == LinkStatus.BLOCKED
    assert len(rec.requests) == 1


def test_ip_classification() -> None:
    for addr in ["8.8.8.8", "2606:4700::1111", PUBLIC]:
        assert is_public_ip(addr), addr
    for addr in [
        "127.0.0.1",
        "10.0.0.1",
        "172.16.0.1",
        "192.168.0.1",
        "169.254.169.254",
        "100.64.0.1",
        "224.0.0.1",
        "0.0.0.0",
        "::1",
        "fe80::1",
        "fc00::1",
        "::ffff:10.0.0.1",
        "2002:0a00:0001::1",
        "198.18.0.1",
        "192.0.2.1",
    ]:
        assert not is_public_ip(addr), addr


# ---------------------------------------------------------------- normal checks
def test_ok_connects_to_the_checked_ip_with_host_header_and_no_credentials() -> None:
    lc, rec = checker(ok)
    result = run(lc, "https://www.example.org/page?x=1")
    assert result.status == LinkStatus.OK and result.http_status == 200
    assert result.final_url == "https://www.example.org/page?x=1"
    (req,) = rec.requests
    assert req.method == "HEAD"
    assert req.url.host == PUBLIC  # pinned to the address the guard approved
    assert req.headers["host"] == "www.example.org"
    assert req.extensions.get("sni_hostname") == "www.example.org"
    assert "authorization" not in req.headers and "cookie" not in req.headers
    assert req.headers["user-agent"].startswith("VIIT-Content-Studio/")


def test_head_not_allowed_falls_back_to_a_tiny_ranged_get() -> None:
    def web(request: httpx.Request) -> httpx.Response:
        return httpx.Response(405) if request.method == "HEAD" else httpx.Response(206)

    lc, rec = checker(web)
    assert run(lc, "https://example.org/").status == LinkStatus.OK
    assert [r.method for r in rec.requests] == ["HEAD", "GET"]
    assert rec.requests[1].headers["range"] == "bytes=0-0"


def test_404_is_broken_and_429_is_unreachable() -> None:
    lc, _ = checker(lambda r: httpx.Response(404))
    assert run(lc, "https://example.org/x").status == LinkStatus.BROKEN
    lc, _ = checker(lambda r: httpx.Response(429))
    assert run(lc, "https://example.org/x").status == LinkStatus.UNREACHABLE


def test_redirect_chain_is_capped_at_five() -> None:
    def loop(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "/again"})

    lc, rec = checker(loop)
    result = run(lc, "https://example.org/start")
    assert result.status == LinkStatus.BROKEN and result.reason == "too many redirects"
    assert len(rec.requests) == 6  # the first request + 5 redirects, then stop


def test_unknown_host_and_timeouts_are_unreachable() -> None:
    lc, _ = checker(ok)
    assert run(lc, "https://no-such-host.example.net/").status == LinkStatus.UNREACHABLE

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    lc, _ = checker(slow)
    assert run(lc, "https://example.org/").status == LinkStatus.UNREACHABLE


class Endless(httpx.AsyncByteStream):
    """A body that never ends; counts how much the checker pulled."""

    def __init__(self) -> None:
        self.pulled = 0

    async def __aiter__(self):  # type: ignore[no-untyped-def]
        while True:
            self.pulled += 4096
            yield b"x" * 4096


def test_body_reading_is_capped() -> None:
    body = Endless()

    def huge(request: httpx.Request) -> httpx.Response:
        return httpx.Response(206 if request.method == "GET" else 405, stream=body)

    lc, _ = checker(huge, max_bytes=10_000)
    assert run(lc, "https://example.org/big").status == LinkStatus.OK
    assert body.pulled <= 2 * (10_000 + 4096)  # stopped near the cap (HEAD + GET)


def test_robots_txt_is_honoured() -> None:
    def web(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private/\n")
        return httpx.Response(200)

    lc, _ = checker(web, check_robots=True)
    assert run(lc, "https://example.org/private/page").status == LinkStatus.ROBOTS_DISALLOWED
    assert run(lc, "https://example.org/public/page").status == LinkStatus.OK


# ---------------------------------------------------------------- stored as link_status
WORKER_URL = os.environ.get(
    "TEST_WORKER_DATABASE_URL",
    "postgresql://worker_app:worker-app-local-only@127.0.0.1:54322/postgres",
)
OFFERING_A = "e0000000-0000-4000-8000-000000000001"
SYLLABUS_A = "5a000000-0000-4000-8000-000000000001"


@pytest.fixture
def resource_list() -> str:
    try:
        conn = psycopg.connect(WORKER_URL, connect_timeout=2)
    except psycopg.Error:
        if os.environ.get("REQUIRE_DB") == "1":
            pytest.fail("database not reachable")
        pytest.skip("local Supabase database not running")
    with conn:
        list_id = str(uuid.uuid4())
        conn.execute(
            "insert into app.resource_lists (id, offering_id, syllabus_version_id, version) "
            "values (%s, %s, %s, (select coalesce(max(version), 0) + 1 from app.resource_lists "
            "where offering_id = %s))",
            (list_id, OFFERING_A, SYLLABUS_A, OFFERING_A),
        )
        urls = [
            "http://gotenberg:3000/",
            "http://db:5432/",
            "http://127.0.0.1/",
            "http://169.254.169.254/",
            "http://[::1]/",
            "https://redirects-to-private.example.org/",
            "http://evil.example.com/",
            "https://example.org/good",
        ]
        for i, url in enumerate(urls):
            conn.execute(
                "insert into app.resource_items (resource_list_id, position, source, url, type) "
                "values (%s, %s, 'faculty', %s, 'article')",
                (list_id, i, url),
            )
    return list_id


def test_refused_urls_are_stored_as_blocked(resource_list: str) -> None:
    def web(request: httpx.Request) -> httpx.Response:
        if request.headers["host"] == "redirects-to-private.example.org":
            return httpx.Response(302, headers={"location": "http://10.0.0.8/"})
        return httpx.Response(200)

    lc, rec = checker(web)

    async def go() -> dict[str, int]:
        pool = create_pool(WORKER_URL, min_size=1, max_size=2)
        await pool.open()
        try:
            return await check_list_items(pool, lc, uuid.UUID(resource_list))
        finally:
            await pool.close()

    assert asyncio.run(go()) == {"blocked": 7, "ok": 1}
    with psycopg.connect(WORKER_URL) as conn:
        rows = conn.execute(
            "select url, link_status::text, link_reason, checked_at is not null "
            "from app.resource_items where resource_list_id = %s order by position",
            (resource_list,),
        ).fetchall()
    assert [r[1] for r in rows] == ["blocked"] * 7 + ["ok"]
    assert all(r[3] for r in rows)
    print(json.dumps([[r[0], r[1], r[2]] for r in rows], indent=1))
    # only the two public hops were ever sent
    assert sorted(r.headers["host"] for r in rec.requests) == [
        "example.org",
        "redirects-to-private.example.org",
    ]


def test_one_network_error_is_retried_before_unreachable() -> None:
    calls = {"n": 0}

    def flaky(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("connection reset", request=request)
        return httpx.Response(200)

    lc, _ = checker(flaky)
    result = run(lc, "https://example.org/page")
    assert result.status == LinkStatus.OK and calls["n"] == 2  # retried once, then fine

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    lc, rec = checker(down)
    result = run(lc, "https://example.org/page")
    assert result.status == LinkStatus.UNREACHABLE and len(rec.requests) == 2  # one retry only

    lc, rec = checker(lambda r: httpx.Response(404))
    assert run(lc, "https://example.org/missing").status == LinkStatus.BROKEN
    assert len(rec.requests) == 1  # an HTTP answer is not retried


# ---------------------------------------------------------------- one run: parallel, limits
def test_run_checks_in_parallel_within_the_overall_and_per_host_limits() -> None:
    for i in range(4):
        DNS.setdefault(f"h{i}.example.org", [PUBLIC])
    live = {"all": 0, "max_all": 0}
    per_host: dict[str, int] = {}
    max_host: dict[str, int] = {}

    async def slow_ok(request: httpx.Request) -> httpx.Response:
        host = request.headers["host"]
        live["all"] += 1
        per_host[host] = per_host.get(host, 0) + 1
        live["max_all"] = max(live["max_all"], live["all"])
        max_host[host] = max(max_host.get(host, 0), per_host[host])
        await asyncio.sleep(0.05)
        live["all"] -= 1
        per_host[host] -= 1
        return httpx.Response(200)

    lc = LinkChecker(
        user_agent="t",
        resolver=fake_resolver,
        transport=httpx.MockTransport(slow_ok),
        throttle=HostThrottle(0),
        check_robots=False,
    )
    urls = [f"https://h{i % 4}.example.org/p{i}" for i in range(24)]
    results = asyncio.run(LinkCheckRun(lc).check_many(urls))
    assert [r.status for r in results] == [LinkStatus.OK] * 24
    assert [r.final_url for r in results] == urls  # same order as asked
    assert live["max_all"] == 8  # 4 hosts x 2: parallel, and never above the caps
    assert max(max_host.values()) == 2


def test_run_skips_a_host_after_two_timeouts() -> None:
    DNS.setdefault("slow.example.org", [PUBLIC])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers["host"] == "slow.example.org":
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(200)

    lc, rec = checker(handler)
    urls = [f"https://slow.example.org/{i}" for i in range(6)] + ["https://example.org/ok"]
    results = asyncio.run(LinkCheckRun(lc, per_host=1).check_many(urls))
    slow_requests = [r for r in rec.requests if r.headers["host"] == "slow.example.org"]
    assert len(slow_requests) == 2  # first link + its retry; then the host is skipped
    assert all(r.status == LinkStatus.UNREACHABLE for r in results[:6])
    assert "skipped after 2 timeouts" in results[5].reason
    assert results[6].status == LinkStatus.OK  # other hosts are unaffected
