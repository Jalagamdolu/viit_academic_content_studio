"""Guarded link checker: does a URL really resolve? (Module 4.)

Every URL a person may see is checked here first, whether it came from a provider API, the
admin catalogue or a faculty member. The SSRF guard runs on EVERY hop:
- http/https only, ports 80/443 only, no user:password@ in the URL;
- the host is resolved here; if ANY address is not public (private, loopback, link-local,
  CGNAT, multicast, reserved, IPv6 local/ULA, IPv4-mapped private) the URL is refused;
- single-label names (``gotenberg``, ``db``) and internal suffixes are refused before DNS;
- the connection goes to the IP we checked (Host header + TLS SNI keep the name), so a
  second DNS answer cannot swap in a private address (no DNS rebinding);
- redirects are followed by hand (max 5), each hop re-checked from scratch;
- connect/read timeouts, a cap on bytes read, no proxies/.netrc (trust_env=False), no
  cookies, no Authorization or other credentials ever sent.
A refused URL is never fetched and is stored as link_status = blocked.
robots.txt is honoured for our user agent (fetched through the same guard).
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
import time
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from typing import Protocol
from urllib.robotparser import RobotFileParser

import httpx
from viit_core.logging import get_logger
from viit_schemas.resources import LinkResult, LinkStatus

log = get_logger("viit_worker.linkcheck")

ALLOWED_SCHEMES = frozenset({"http", "https"})
ALLOWED_PORTS = frozenset({80, 443})
MAX_REDIRECTS = 5
INTERNAL_SUFFIXES = (".local", ".localhost", ".internal", ".lan", ".home.arpa", ".intranet")
REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})

Resolver = Callable[[str, int], Awaitable[list[str]]]


class BlockedUrlError(Exception):
    """The SSRF guard refused this URL (never fetched)."""


async def system_resolver(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(
        host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP
    )
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


def is_public_ip(value: str) -> bool:
    """True only for globally routable unicast addresses."""
    ip = ipaddress.ip_address(value.split("%", 1)[0])  # drop an IPv6 zone id
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if isinstance(ip, ipaddress.IPv6Address) and ip.sixtofour is not None:
        ip = ip.sixtofour
    return bool(
        ip.is_global
        and not ip.is_multicast
        and not ip.is_private
        and not ip.is_loopback
        and not ip.is_link_local
        and not ip.is_reserved
        and not ip.is_unspecified
    )


def _ip_literal(host: str) -> str | None:
    try:
        return str(ipaddress.ip_address(host.strip("[]")))
    except ValueError:
        return None


async def guard(url: httpx.URL, resolver: Resolver) -> str:
    """Validate one hop; return the (public) IP to connect to, or raise BlockedUrlError."""
    if url.scheme not in ALLOWED_SCHEMES:
        raise BlockedUrlError(f"scheme {url.scheme!r} not allowed")
    port = url.port or (443 if url.scheme == "https" else 80)
    if port not in ALLOWED_PORTS:
        raise BlockedUrlError(f"port {port} not allowed")
    if url.userinfo:
        raise BlockedUrlError("credentials in URL")
    host = url.host
    if not host:
        raise BlockedUrlError("no host")
    literal = _ip_literal(host)
    if literal is None:
        name = host.rstrip(".").lower()
        if "." not in name or name == "localhost" or name.endswith(INTERNAL_SUFFIXES):
            raise BlockedUrlError("internal host name")
        try:
            addresses = await resolver(name, port)
        except (OSError, UnicodeError) as exc:
            raise _UnresolvableError(f"DNS: {type(exc).__name__}") from exc
        if not addresses:
            raise _UnresolvableError("DNS: no address")
    else:
        addresses = [literal]
    bad = [a for a in addresses if not is_public_ip(a)]
    if bad:
        raise BlockedUrlError("resolves to a non-public address")
    return addresses[0]


class _UnresolvableError(Exception):
    pass


class HostThrottle:
    """At most one request per `interval_s` per host (politeness; LinkCheckRun also caps
    concurrent requests per host)."""

    def __init__(self, interval_s: float = 0.25) -> None:
        self._interval = interval_s
        self._next: dict[str, float] = {}
        self._lock = asyncio.Lock()

    async def wait(self, host: str) -> None:
        async with self._lock:
            now = time.monotonic()
            at = max(now, self._next.get(host, 0.0))
            self._next[host] = at + self._interval
        if at > now:
            await asyncio.sleep(at - now)


class LinkChecker:
    def __init__(
        self,
        *,
        user_agent: str,
        resolver: Resolver = system_resolver,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_s: float = 5.0,
        max_bytes: int = 1_048_576,
        throttle: HostThrottle | None = None,
        check_robots: bool = True,
    ) -> None:
        self._ua = user_agent
        self._resolver = resolver
        self._transport = transport
        self._timeout = httpx.Timeout(timeout_s, connect=min(5.0, timeout_s))
        self._max_bytes = max_bytes
        self._throttle = throttle or HostThrottle()
        self._check_robots = check_robots
        self._robots: dict[str, RobotFileParser | None] = {}

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=self._transport,
            timeout=self._timeout,
            follow_redirects=False,  # every hop goes through guard()
            trust_env=False,  # no proxies, no .netrc credentials
            headers={"User-Agent": self._ua, "Accept": "*/*"},
        )

    async def _send(
        self, client: httpx.AsyncClient, method: str, url: httpx.URL, ip: str, *, ranged: bool
    ) -> tuple[int, str | None]:
        """One request to the checked IP; returns (status, Location). Reads at most max_bytes."""
        await self._throttle.wait(url.host)
        target = url.copy_with(host=ip)
        headers = {"Host": url.netloc.decode("ascii")}
        if ranged:
            headers["Range"] = "bytes=0-0"
        extensions = {"sni_hostname": url.host} if url.scheme == "https" else {}
        request = client.build_request(method, target, headers=headers, extensions=extensions)
        response = await client.send(request, stream=True)
        try:
            read = 0
            if not response.is_stream_consumed:  # (in-memory responses are already read)
                async for chunk in response.aiter_raw():
                    read += len(chunk)
                    if read >= self._max_bytes:
                        break
        finally:
            await response.aclose()
        return response.status_code, response.headers.get("location")

    async def _robots_allows(self, client: httpx.AsyncClient, url: httpx.URL) -> bool:
        origin = f"{url.scheme}://{url.netloc.decode('ascii')}"
        if origin not in self._robots:
            parser: RobotFileParser | None = None
            robots_url = httpx.URL(origin + "/robots.txt")
            try:
                ip = await guard(robots_url, self._resolver)
                await self._throttle.wait(robots_url.host)
                target = robots_url.copy_with(host=ip)
                ext = {"sni_hostname": robots_url.host} if robots_url.scheme == "https" else {}
                req = client.build_request(
                    "GET",
                    target,
                    headers={"Host": robots_url.netloc.decode("ascii")},
                    extensions=ext,
                )
                resp = await client.send(req, stream=True)
                try:
                    body = b""
                    if resp.is_stream_consumed:
                        body = resp.content[:512_000]
                    else:
                        async for chunk in resp.aiter_raw():
                            body += chunk
                            if len(body) >= min(self._max_bytes, 512_000):
                                break
                finally:
                    await resp.aclose()
                if resp.status_code == 200:
                    parser = RobotFileParser()
                    parser.parse(body.decode("utf-8", "replace").splitlines())
            except (BlockedUrlError, _UnresolvableError, httpx.HTTPError):
                parser = None  # no readable robots.txt: allowed
            self._robots[origin] = parser
        parser = self._robots[origin]
        return parser is None or parser.can_fetch(self._ua, str(url))

    async def check(self, raw_url: str, *, retry: bool = True) -> LinkResult:
        """Check once; a network-level failure (DNS, connect, timeout: no HTTP status) is
        retried once right away (unless retry=False) before the link is marked unreachable."""
        result = await self._check_once(raw_url)
        if retry and is_network_failure(result):
            log.info("linkcheck.retry", reason=result.reason)
            result = await self._check_once(raw_url)
        return result

    async def _check_once(self, raw_url: str) -> LinkResult:
        now = datetime.now(UTC)
        try:
            url = httpx.URL(raw_url)
        except (httpx.InvalidURL, ValueError):
            return LinkResult(status=LinkStatus.BLOCKED, reason="invalid URL", checked_at=now)
        async with self._client() as client:
            for hop in range(MAX_REDIRECTS + 1):
                try:
                    ip = await guard(url, self._resolver)
                except BlockedUrlError as exc:
                    log.info("linkcheck.blocked", reason=str(exc), hop=hop)
                    return LinkResult(
                        status=LinkStatus.BLOCKED, reason=str(exc), hops=hop, checked_at=now
                    )
                except _UnresolvableError as exc:
                    return LinkResult(
                        status=LinkStatus.UNREACHABLE, reason=str(exc), hops=hop, checked_at=now
                    )
                try:
                    if self._check_robots and not await self._robots_allows(client, url):
                        return LinkResult(
                            status=LinkStatus.ROBOTS_DISALLOWED,
                            reason="robots.txt disallows our user agent",
                            final_url=str(url),
                            hops=hop,
                            checked_at=now,
                        )
                    status, location = await self._send(client, "HEAD", url, ip, ranged=False)
                    if status in (400, 403, 405, 501):  # HEAD not supported: tiny ranged GET
                        status, location = await self._send(client, "GET", url, ip, ranged=True)
                except httpx.TimeoutException:
                    return LinkResult(
                        status=LinkStatus.UNREACHABLE, reason="timeout", hops=hop, checked_at=now
                    )
                except httpx.HTTPError as exc:
                    return LinkResult(
                        status=LinkStatus.UNREACHABLE,
                        reason=type(exc).__name__,
                        hops=hop,
                        checked_at=now,
                    )
                if status in REDIRECT_CODES and location:
                    if hop == MAX_REDIRECTS:
                        return LinkResult(
                            status=LinkStatus.BROKEN,
                            http_status=status,
                            reason="too many redirects",
                            hops=hop,
                            checked_at=now,
                        )
                    try:
                        url = url.join(location)
                    except (httpx.InvalidURL, ValueError):
                        return LinkResult(
                            status=LinkStatus.BLOCKED,
                            reason="invalid redirect",
                            hops=hop,
                            checked_at=now,
                        )
                    continue
                if 200 <= status < 300:
                    result = LinkStatus.OK
                elif status == 429 or status >= 500:
                    result = LinkStatus.UNREACHABLE  # try again later
                else:
                    result = LinkStatus.BROKEN
                return LinkResult(
                    status=result,
                    http_status=status,
                    final_url=str(url),
                    reason="" if result == LinkStatus.OK else f"HTTP {status}",
                    hops=hop,
                    checked_at=now,
                )
        raise AssertionError("unreachable")  # pragma: no cover


def is_network_failure(result: LinkResult) -> bool:
    return result.status == LinkStatus.UNREACHABLE and result.http_status is None


class SupportsCheck(Protocol):
    async def check(self, raw_url: str, *, retry: bool = True) -> LinkResult: ...


class LinkCheckRun:
    """The link checks of one run (a search, a re-check): at most `concurrency` at once and
    `per_host` per host; a host that timed out `host_max_timeouts` times is skipped for the
    rest of the run (its links are reported unreachable without another request)."""

    def __init__(
        self,
        checker: SupportsCheck,
        *,
        concurrency: int = 8,
        per_host: int = 2,
        host_max_timeouts: int = 2,
    ) -> None:
        self._checker = checker
        self._all = asyncio.Semaphore(concurrency)
        self._per_host = per_host
        self._host_max_timeouts = host_max_timeouts
        self._hosts: dict[str, asyncio.Semaphore] = {}
        self._timeouts: dict[str, int] = {}

    def _skipped(self, host: str) -> bool:
        return self._timeouts.get(host, 0) >= self._host_max_timeouts

    async def check(self, raw_url: str) -> LinkResult:
        try:
            host = (httpx.URL(raw_url).host or "").lower()
        except (httpx.InvalidURL, ValueError):
            host = ""
        sem = self._hosts.setdefault(host, asyncio.Semaphore(self._per_host))
        async with sem, self._all:  # wait for the host first, so idle hosts are not starved
            result = await self._once(raw_url, host)
            if is_network_failure(result) and not self._skipped(host):
                log.info("linkcheck.retry", reason=result.reason)  # one retry, right away
                result = await self._once(raw_url, host)
        return result

    async def _once(self, raw_url: str, host: str) -> LinkResult:
        if self._skipped(host):
            return LinkResult(
                status=LinkStatus.UNREACHABLE,
                reason=f"host skipped after {self._host_max_timeouts} timeouts",
                checked_at=datetime.now(UTC),
            )
        result = await self._checker.check(raw_url, retry=False)
        if result.reason == "timeout" and result.http_status is None:
            self._timeouts[host] = self._timeouts.get(host, 0) + 1
            if self._skipped(host):
                log.info("linkcheck.host_skipped", host=host)
        return result

    async def check_many(self, urls: Sequence[str]) -> list[LinkResult]:
        """Check all URLs concurrently (within the limits); results in the same order."""
        return list(await asyncio.gather(*(self.check(u) for u in urls)))


def user_agent(contact: str) -> str:
    """Identifying User-Agent (Wikimedia / Open Library policies ask for a contact)."""
    who = f"; {contact}" if contact else ""
    return f"VIIT-Content-Studio/0.1 (course resource link checker{who})"
