"""
zen_proxy.py - Async HTTP/HTTPS forward proxy for opencode-unlimited.

Listens on a local TCP port and routes traffic through the active egress lane
managed by :class:`ProxyChain`.

* HTTPS arrives as ``CONNECT host:port``. The tunnel is opened through the
  current lane (directly or via SOCKS5). If that fails, the next lanes are
  tried before the client gets a 502. Bytes are then spliced both ways.
* Plain HTTP requests (absolute-form URLs) are forwarded with httpx and
  streamed back chunk by chunk, so server-sent events are not buffered. A 429
  or a connection error rotates the lane and retries once.

Built on raw asyncio streams. The earlier aiohttp version could not route
CONNECT: aiohttp's router can't match the authority-form target
(``host:443``), so every HTTPS request got a 404.
"""

from __future__ import annotations

import asyncio
import logging
import ssl
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Optional
from urllib.parse import urlsplit

import httpx
from rich.console import Console

from ..constants import DEFAULT_PROXY_PORT, RATE_LIMIT_STATUS_CODE
from .proxy_chain import Lane, ProxyChain

log = logging.getLogger(__name__)
console = Console()

# ---------------------------------------------------------------------------
# Types and helpers
# ---------------------------------------------------------------------------

# Invoked as ``callback(url=..., lane=..., retry_after=...)`` on every 429.
# The proxy owns lane rotation, so the callback must not rotate again.
ZenGuardCallback = Callable[..., Awaitable[None]]


def parse_retry_after(value: Optional[str]) -> Optional[int]:
    """Parse a ``Retry-After`` header given in seconds. Return None if absent or invalid."""
    if value is None:
        return None
    try:
        seconds = int(value.strip())
    except ValueError:
        return None
    return seconds if seconds >= 0 else None


# Hop-by-hop headers (RFC 9110 section 7.6.1) plus identity-leaking ones.
HOP_BY_HOP_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailer",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "x-forwarded-for",
        "x-real-ip",
        "forwarded",
    }
)

CONNECT_TIMEOUT = 15.0
# LLM responses can stream for minutes; `read` bounds the gap between chunks.
UPSTREAM_TIMEOUT = httpx.Timeout(connect=15.0, read=300.0, write=60.0, pool=30.0)
TUNNEL_BUF_SIZE = 65536
MAX_HEADER_BYTES = 64 * 1024
MAX_BODY_BYTES = 64 * 1024 * 1024
# First attempt plus one retry on another lane.
HTTP_ATTEMPTS = 2


def _default_ssl_context() -> ssl.SSLContext:
    """Verifying TLS context using certifi's CA bundle (what httpx uses by default)."""
    import certifi

    return ssl.create_default_context(cafile=certifi.where())


class ProxyRequestError(Exception):
    """A client request we answer with an error status instead of forwarding."""

    def __init__(self, status: int, reason: str) -> None:
        super().__init__(f"{status} {reason}")
        self.status = status
        self.reason = reason


@dataclass
class _Request:
    method: str
    target: str
    version: str
    headers: list[tuple[str, str]] = field(default_factory=list)

    def header(self, name: str) -> Optional[str]:
        name = name.lower()
        for k, v in self.headers:
            if k.lower() == name:
                return v
        return None

    def wants_keep_alive(self) -> bool:
        conn = (self.header("connection") or self.header("proxy-connection") or "").lower()
        if self.version == "HTTP/1.0":
            return "keep-alive" in conn
        return "close" not in conn


async def _read_head(reader: asyncio.StreamReader) -> Optional[_Request]:
    """Read and parse one request head. Returns None on a clean EOF."""
    try:
        raw = await reader.readuntil(b"\r\n\r\n")
    except asyncio.IncompleteReadError as exc:
        if not exc.partial.strip():
            return None
        raise ProxyRequestError(400, "Bad Request") from exc
    except asyncio.LimitOverrunError as exc:
        raise ProxyRequestError(431, "Request Header Fields Too Large") from exc

    lines = raw.decode("latin-1").split("\r\n")
    parts = lines[0].split(" ")
    if len(parts) != 3 or not parts[2].startswith("HTTP/"):
        raise ProxyRequestError(400, "Bad Request")
    method, target, version = parts

    headers: list[tuple[str, str]] = []
    for line in lines[1:]:
        if not line:
            continue
        name, sep, value = line.partition(":")
        if not sep or not name.strip():
            raise ProxyRequestError(400, "Bad Request")
        headers.append((name.strip(), value.strip()))
    return _Request(method.upper(), target, version, headers)


async def _read_chunked(reader: asyncio.StreamReader) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        line = await reader.readuntil(b"\r\n")
        try:
            size = int(line.split(b";", 1)[0].strip(), 16)
        except ValueError as exc:
            raise ProxyRequestError(400, "Bad Request") from exc
        if size == 0:
            # Skip optional trailers up to the terminating blank line.
            while await reader.readuntil(b"\r\n") != b"\r\n":
                pass
            return b"".join(chunks)
        total += size
        if total > MAX_BODY_BYTES:
            raise ProxyRequestError(413, "Content Too Large")
        chunks.append(await reader.readexactly(size))
        await reader.readexactly(2)


async def _read_body(reader: asyncio.StreamReader, req: _Request) -> bytes:
    if "chunked" in (req.header("transfer-encoding") or "").lower():
        return await _read_chunked(reader)
    length = req.header("content-length")
    if length is None:
        return b""
    try:
        n = int(length)
    except ValueError as exc:
        raise ProxyRequestError(400, "Bad Request") from exc
    if n < 0:
        raise ProxyRequestError(400, "Bad Request")
    if n > MAX_BODY_BYTES:
        raise ProxyRequestError(413, "Content Too Large")
    return await reader.readexactly(n)


def split_host_port(target: str, default_port: int = 443) -> Optional[tuple[str, int]]:
    """Parse ``host:port`` / ``[v6]:port`` / ``host``. Returns None if invalid."""
    target = target.strip()
    if target.startswith("["):
        end = target.find("]")
        if end == -1:
            return None
        host, rest = target[1:end], target[end + 1 :]
        if rest and not rest.startswith(":"):
            return None
        port_str = rest[1:]
    else:
        host, sep, port_str = target.rpartition(":")
        if not sep:
            host, port_str = target, ""
    if not host:
        return None
    if not port_str:
        return host, default_port
    if not port_str.isdigit():
        return None
    port = int(port_str)
    if not 1 <= port <= 65535:
        return None
    return host, port


async def _write_simple(writer: asyncio.StreamWriter, status: int, reason: str) -> None:
    body = reason.encode()
    writer.write(
        (
            f"HTTP/1.1 {status} {reason}\r\n"
            "Content-Type: text/plain; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Connection: close\r\n\r\n"
        ).encode("latin-1")
        + body
    )
    with suppress(ConnectionError, OSError):
        await writer.drain()


# ---------------------------------------------------------------------------
# ZenProxy
# ---------------------------------------------------------------------------


class ZenProxy:
    """
    Local HTTP/HTTPS forward proxy that delegates egress routing to
    :class:`ProxyChain`.

    Parameters
    ----------
    host:
        Interface to bind (e.g. ``"127.0.0.1"``).
    port:
        TCP port to listen on. ``0`` picks a free port (see :attr:`port`).
    proxy_chain:
        A live :class:`ProxyChain` instance governing egress lanes.
    zen_guard_callback:
        Async callable awaited with ``url``, ``lane`` and ``retry_after``
        keyword arguments when a 429 is seen, before the retry.
    """

    def __init__(
        self,
        host: str,
        port: int,
        proxy_chain: ProxyChain,
        zen_guard_callback: ZenGuardCallback,
    ) -> None:
        self._host = host
        self._port = port
        self._chain = proxy_chain
        self._zen_guard = zen_guard_callback
        self._server: Optional[asyncio.AbstractServer] = None
        self._clients: dict[Optional[str], httpx.AsyncClient] = {}
        self._connections: set[asyncio.Task] = set()
        # One TLS context for all upstream clients. Building one loads the CA
        # bundle (~0.7s on Windows); per-lane contexts made the first request
        # after every rotation that much slower.
        self._ssl_context: Optional[ssl.SSLContext] = None
        log.debug("ZenProxy created - will bind %s:%d", host, port)

    @property
    def port(self) -> int:
        """The bound port once started (useful when constructed with port 0)."""
        if self._server is not None and self._server.sockets:
            return int(self._server.sockets[0].getsockname()[1])
        return self._port

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Start listening."""
        if self._ssl_context is None:
            self._ssl_context = await asyncio.get_running_loop().run_in_executor(
                None, _default_ssl_context
            )
        self._server = await asyncio.start_server(
            self._handle_client, self._host, self._port, limit=MAX_HEADER_BYTES
        )
        console.print(
            f"[bold green]ZenProxy[/bold green] listening on "
            f"[bold]{self._host}:{self.port}[/bold] "
            f"(lane: [cyan]{self._chain.current_lane.value}[/cyan])"
        )
        log.info("ZenProxy started on %s:%d", self._host, self.port)

    async def stop(self) -> None:
        """Stop listening, drop open connections and close upstream clients."""
        log.info("ZenProxy shutting down...")
        if self._server is not None:
            self._server.close()
        for task in list(self._connections):
            task.cancel()
        await asyncio.gather(*self._connections, return_exceptions=True)
        if self._server is not None:
            with suppress(Exception):
                await self._server.wait_closed()
            self._server = None
        for client in self._clients.values():
            with suppress(Exception):
                await client.aclose()
        self._clients.clear()
        console.print("[bold red]ZenProxy stopped.[/bold red]")

    # ------------------------------------------------------------------
    # Connection loop
    # ------------------------------------------------------------------

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._connections.add(task)
        try:
            while True:
                try:
                    req = await _read_head(reader)
                    if req is None:
                        break
                    if req.method == "CONNECT":
                        await self._handle_connect(req, reader, writer)
                        break
                    if not await self._handle_http(req, reader, writer):
                        break
                except ProxyRequestError as exc:
                    await _write_simple(writer, exc.status, exc.reason)
                    break
        except (ConnectionError, OSError, asyncio.IncompleteReadError):
            pass
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001
            log.exception("Unhandled error in proxy connection")
        finally:
            if task is not None:
                self._connections.discard(task)
            writer.close()

    def _lane_order(self) -> list[Lane]:
        """Lanes to try for a new connection: current lane first, then the rest in order."""
        lanes = self._chain.lanes
        current = self._chain.current_lane
        i = lanes.index(current) if current in lanes else 0
        return lanes[i:] + lanes[:i]

    def _record_failure(self, lane: Lane) -> None:
        """Count a failure; rotate away only if this was the current lane and it went unhealthy."""
        self._chain.mark_failed(lane)
        status = self._chain._statuses.get(lane)
        if lane == self._chain.current_lane and status is not None and not status.healthy:
            self._chain.rotate()

    # ------------------------------------------------------------------
    # CONNECT (HTTPS)
    # ------------------------------------------------------------------

    async def _open_upstream(
        self, lane: Lane, host: str, port: int
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        socks_url = self._chain.get_socks_url(lane)
        if socks_url:
            return await _open_socks5_tunnel(socks_url, host, port)
        # Happy Eyeballs (RFC 8305): race IPv6/IPv4 instead of waiting for a
        # refused or blackholed address. Without it, "localhost" -> ::1 cost
        # ~2s per tunnel on Windows when the server only listens on IPv4.
        return await asyncio.open_connection(host, port, happy_eyeballs_delay=0.25)

    async def _handle_connect(
        self,
        req: _Request,
        client_r: asyncio.StreamReader,
        client_w: asyncio.StreamWriter,
    ) -> None:
        dest = split_host_port(req.target, 443)
        if dest is None:
            await _write_simple(client_w, 400, "Bad Request")
            return
        host, port = dest

        upstream: Optional[tuple[asyncio.StreamReader, asyncio.StreamWriter]] = None
        for lane in self._lane_order():
            try:
                upstream = await asyncio.wait_for(
                    self._open_upstream(lane, host, port), CONNECT_TIMEOUT
                )
            except Exception as exc:  # noqa: BLE001
                log.warning("CONNECT %s:%d failed on lane %s: %s", host, port, lane.value, exc)
                self._record_failure(lane)
                continue
            self._chain.mark_success(lane)
            log.debug("CONNECT %s:%d via lane %s", host, port, lane.value)
            break

        if upstream is None:
            await _write_simple(client_w, 502, "Bad Gateway")
            return

        up_r, up_w = upstream
        client_w.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        await client_w.drain()

        async def _pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
            try:
                while True:
                    data = await src.read(TUNNEL_BUF_SIZE)
                    if not data:
                        break
                    dst.write(data)
                    await dst.drain()
            except (ConnectionError, OSError):
                pass
            finally:
                # Propagate the half-close so the other side sees EOF.
                with suppress(Exception):
                    if dst.can_write_eof():
                        dst.write_eof()

        try:
            await asyncio.gather(_pipe(client_r, up_w), _pipe(up_r, client_w))
        finally:
            up_w.close()

    # ------------------------------------------------------------------
    # Plain HTTP
    # ------------------------------------------------------------------

    def _get_client(self, proxy_url: Optional[str]) -> httpx.AsyncClient:
        client = self._clients.get(proxy_url)
        if client is None:
            client = httpx.AsyncClient(
                proxy=proxy_url,
                verify=self._ssl_context or _default_ssl_context(),
                timeout=UPSTREAM_TIMEOUT,
                follow_redirects=False,  # a proxy passes 3xx through to the client
                trust_env=False,  # never loop back through HTTP(S)_PROXY pointing at us
            )
            # Don't add httpx's own User-Agent/Accept headers to forwarded requests.
            client.headers = httpx.Headers()
            self._clients[proxy_url] = client
        return client

    async def _send(
        self, lane: Lane, method: str, url: str, headers: list[tuple[str, str]], body: bytes
    ) -> httpx.Response:
        client = self._get_client(self._chain.get_socks_url(lane))
        content = body if body or method in {"POST", "PUT", "PATCH"} else None
        request = client.build_request(method, url, headers=headers, content=content)
        return await client.send(request, stream=True)

    async def _on_rate_limit(self, url: str, lane: Lane, response: httpx.Response) -> None:
        """Mark the lane, notify the guard, rotate exactly once."""
        log.warning("429 on lane %s for %s - invoking zen_guard and rotating.", lane.value, url)
        console.print(
            f"[bold yellow]Rate-limited[/bold yellow] on lane [cyan]{lane.value}[/cyan]. Rotating..."
        )
        self._chain.mark_failed(lane)
        try:
            await self._zen_guard(
                url=url,
                lane=lane.value,
                retry_after=parse_retry_after(response.headers.get("retry-after")),
            )
        except Exception as exc:  # noqa: BLE001
            log.error("zen_guard callback raised: %s", exc)
        new_lane = self._chain.rotate()
        console.print(f"[green]Retrying via lane [bold]{new_lane.value}[/bold]...[/green]")

    async def _handle_http(
        self,
        req: _Request,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> bool:
        """Forward one request. Returns True if the client connection can be reused."""
        body = await _read_body(reader, req)
        keep_alive = req.wants_keep_alive()

        url = req.target
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.netloc:
            # Origin-form ("/path") means the client talked to us as a server, not a proxy.
            await _write_simple(writer, 400, "Bad Request")
            return False

        drop = set(HOP_BY_HOP_HEADERS) | {"content-length"}
        conn_header = req.header("connection") or ""
        drop |= {t.strip().lower() for t in conn_header.split(",") if t.strip()}
        headers = [(k, v) for k, v in req.headers if k.lower() not in drop]

        resp: Optional[httpx.Response] = None
        fallback: Optional[tuple[httpx.Response, bytes]] = None
        for attempt in range(HTTP_ATTEMPTS):
            lane = self._chain.current_lane
            last = attempt + 1 == HTTP_ATTEMPTS
            try:
                resp = await self._send(lane, req.method, url, headers, body)
            except httpx.TransportError as exc:
                log.warning("%s %s failed on lane %s: %s", req.method, url, lane.value, exc)
                self._chain.mark_failed(lane)
                if not last:
                    self._chain.rotate()
                    continue
                resp = None
                break

            if resp.status_code == RATE_LIMIT_STATUS_CODE and not last:
                raw = b"".join([chunk async for chunk in resp.aiter_raw()])
                await resp.aclose()
                fallback = (resp, raw)
                await self._on_rate_limit(url, lane, resp)
                continue

            if resp.status_code != RATE_LIMIT_STATUS_CODE:
                self._chain.mark_success(lane)
            if attempt:
                log.info("Retry on lane %s returned HTTP %d.", lane.value, resp.status_code)
            break

        if resp is None:
            if fallback is None:
                await _write_simple(writer, 502, "Bad Gateway")
                return False
            resp, raw_body = fallback
            return await self._write_response(writer, req, resp, keep_alive, raw_body)
        return await self._write_response(writer, req, resp, keep_alive, None)

    async def _write_response(
        self,
        writer: asyncio.StreamWriter,
        req: _Request,
        resp: httpx.Response,
        keep_alive: bool,
        raw_body: Optional[bytes],
    ) -> bool:
        try:
            no_body = (
                req.method == "HEAD"
                or resp.status_code in {204, 304}
                or 100 <= resp.status_code < 200
            )
            upstream_len = resp.headers.get("content-length")
            out = [
                (k, v)
                for k, v in resp.headers.multi_items()
                if k.lower() not in HOP_BY_HOP_HEADERS and k.lower() != "content-length"
            ]

            chunked = False
            if raw_body is not None:
                out.append(("Content-Length", str(len(raw_body))))
            elif no_body:
                if upstream_len is not None:
                    out.append(("Content-Length", upstream_len))
            elif upstream_len is not None:
                out.append(("Content-Length", upstream_len))
            elif req.version == "HTTP/1.1":
                chunked = True
                out.append(("Transfer-Encoding", "chunked"))
            else:
                keep_alive = False  # body ends when we close

            out.append(("Connection", "keep-alive" if keep_alive else "close"))
            head = f"HTTP/1.1 {resp.status_code} {resp.reason_phrase or ''}\r\n"
            head += "".join(f"{k}: {v}\r\n" for k, v in out) + "\r\n"
            writer.write(head.encode("latin-1", errors="replace"))

            if raw_body is not None:
                if not no_body:
                    writer.write(raw_body)
                await writer.drain()
            elif not no_body:
                async for chunk in resp.aiter_raw():
                    if not chunk:
                        continue
                    if chunked:
                        writer.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
                    else:
                        writer.write(chunk)
                    await writer.drain()
                if chunked:
                    writer.write(b"0\r\n\r\n")
                await writer.drain()
            else:
                await writer.drain()
        finally:
            await resp.aclose()
        log.debug("<- HTTP %d  %s", resp.status_code, req.target)
        return keep_alive


# ---------------------------------------------------------------------------
# SOCKS5 tunnel helper
# ---------------------------------------------------------------------------


async def _open_socks5_tunnel(
    socks_url: str,
    dest_host: str,
    dest_port: int,
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """
    Open a TCP connection through a SOCKS5 proxy (no auth) and return
    ``(reader, writer)`` positioned just after the handshake.

    The destination is sent as a hostname (ATYP 0x03) so DNS resolves on the
    proxy side, which Tor requires.
    """
    parsed = urlsplit(socks_url)
    proxy_host = parsed.hostname or "127.0.0.1"
    proxy_port = parsed.port or 1080

    reader, writer = await asyncio.open_connection(proxy_host, proxy_port)
    try:
        writer.write(b"\x05\x01\x00")  # VER=5, NMETHODS=1, METHOD=no-auth
        await writer.drain()
        greeting = await reader.readexactly(2)
        if greeting[0] != 0x05 or greeting[1] != 0x00:
            raise ConnectionError(f"SOCKS5 proxy at {proxy_host}:{proxy_port} rejected auth method.")

        host_bytes = dest_host.encode("idna")
        if len(host_bytes) > 255:
            raise ConnectionError("Destination hostname too long for SOCKS5.")
        writer.write(
            b"\x05\x01\x00\x03"
            + bytes([len(host_bytes)])
            + host_bytes
            + dest_port.to_bytes(2, "big")
        )
        await writer.drain()

        response = await reader.readexactly(4)  # VER REP RSV ATYP
        if response[1] != 0x00:
            raise ConnectionError(f"SOCKS5 CONNECT rejected: reply code {response[1]:#04x}")

        atyp = response[3]
        if atyp == 0x01:
            await reader.readexactly(4 + 2)
        elif atyp == 0x03:
            domain_len = (await reader.readexactly(1))[0]
            await reader.readexactly(domain_len + 2)
        elif atyp == 0x04:
            await reader.readexactly(16 + 2)
        else:
            raise ConnectionError(f"SOCKS5 reply has unknown address type {atyp:#04x}")
    except BaseException:
        writer.close()
        raise

    return reader, writer


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


async def run_proxy(
    config,
    proxy_chain: ProxyChain,
    zen_guard_callback: ZenGuardCallback,
) -> None:
    """Run :class:`ZenProxy` until SIGINT/SIGTERM."""
    host: str = getattr(config, "proxy_host", "127.0.0.1")
    port: int = getattr(config, "proxy_port", DEFAULT_PROXY_PORT)

    proxy = ZenProxy(host=host, port=port, proxy_chain=proxy_chain, zen_guard_callback=zen_guard_callback)
    await proxy.start()

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    import signal as _signal

    for sig_name in ("SIGINT", "SIGTERM"):
        with suppress(AttributeError, NotImplementedError, ValueError):
            # Windows does not support add_signal_handler.
            loop.add_signal_handler(getattr(_signal, sig_name), stop_event.set)

    console.print("[dim]Press Ctrl+C to stop ZenProxy.[/dim]")
    try:
        await stop_event.wait()
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        await proxy.stop()
