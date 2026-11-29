"""
Tests for HTTPS CONNECT tunnelling, SOCKS5 lanes, lane failover, and
streaming/pass-through behaviour of plain HTTP forwarding.

Everything runs against local servers: a TCP echo upstream, a minimal SOCKS5
server, and an aiohttp HTTP upstream.
"""

from __future__ import annotations

import asyncio
import socket
import time

import httpx
import pytest
from aiohttp import web

from opencode_unlimited.proxy.proxy_chain import Lane, ProxyChain
from opencode_unlimited.proxy.zen_proxy import ZenProxy, split_host_port


class _Cfg:
    def __init__(self, lanes: list[str]) -> None:
        self.lanes_priority = lanes


async def _noop_guard(**_: object) -> None:
    return None


def _closed_port() -> int:
    """A localhost port with nothing listening on it."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _echo_server() -> tuple[asyncio.AbstractServer, int]:
    async def echo(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        while data := await r.read(1024):
            w.write(b"ECHO:" + data)
            await w.drain()
        w.close()

    srv = await asyncio.start_server(echo, "127.0.0.1", 0)
    return srv, srv.sockets[0].getsockname()[1]


async def _socks5_server() -> tuple[asyncio.AbstractServer, int, list[tuple[str, int]]]:
    """Minimal no-auth SOCKS5 server (domain ATYP only). Records destinations."""
    seen: list[tuple[str, int]] = []

    async def handle(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        await r.readexactly(3)
        w.write(b"\x05\x00")
        hdr = await r.readexactly(4)
        assert hdr[3] == 0x03
        n = (await r.readexactly(1))[0]
        host = (await r.readexactly(n)).decode()
        port = int.from_bytes(await r.readexactly(2), "big")
        seen.append((host, port))
        up_r, up_w = await asyncio.open_connection(host, port)
        w.write(b"\x05\x00\x00\x01" + bytes(4) + b"\x00\x00")
        await w.drain()

        async def pipe(a: asyncio.StreamReader, b: asyncio.StreamWriter) -> None:
            while data := await a.read(4096):
                b.write(data)
                await b.drain()
            if b.can_write_eof():
                b.write_eof()

        await asyncio.gather(pipe(r, up_w), pipe(up_r, w), return_exceptions=True)
        w.close()
        up_w.close()

    srv = await asyncio.start_server(handle, "127.0.0.1", 0)
    return srv, srv.sockets[0].getsockname()[1], seen


async def _connect_and_ping(proxy_port: int, target: str) -> tuple[bytes, bytes]:
    r, w = await asyncio.open_connection("127.0.0.1", proxy_port)
    w.write(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
    await w.drain()
    head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 5)
    body = b""
    if head.startswith(b"HTTP/1.1 200"):
        w.write(b"ping")
        await w.drain()
        body = await asyncio.wait_for(r.read(100), 5)
    w.close()
    return head, body


# ---------------------------------------------------------------------------
# CONNECT
# ---------------------------------------------------------------------------


async def test_connect_tunnel_direct() -> None:
    """Regression: aiohttp router answered every CONNECT with 404."""
    srv, up = await _echo_server()
    proxy = ZenProxy("127.0.0.1", 0, ProxyChain(_Cfg(["direct"])), _noop_guard)
    await proxy.start()
    try:
        head, body = await _connect_and_ping(proxy.port, f"127.0.0.1:{up}")
        assert head.startswith(b"HTTP/1.1 200")
        assert body == b"ECHO:ping"
    finally:
        await proxy.stop()
        srv.close()


async def test_connect_tunnel_via_socks5_lane() -> None:
    srv, up = await _echo_server()
    socks, socks_port, seen = await _socks5_server()
    chain = ProxyChain(_Cfg(["tor", "direct"]))
    chain.get_socks_url = (  # type: ignore[method-assign]
        lambda lane=None: f"socks5://127.0.0.1:{socks_port}"
        if (lane or chain.current_lane) == Lane.TOR
        else None
    )
    proxy = ZenProxy("127.0.0.1", 0, chain, _noop_guard)
    await proxy.start()
    try:
        head, body = await _connect_and_ping(proxy.port, f"127.0.0.1:{up}")
        assert head.startswith(b"HTTP/1.1 200")
        assert body == b"ECHO:ping"
        assert seen == [("127.0.0.1", up)]
    finally:
        await proxy.stop()
        srv.close()
        socks.close()


async def test_connect_fails_over_when_lane_is_down() -> None:
    """A dead SOCKS lane must not fail the request; the next lane is tried."""
    srv, up = await _echo_server()
    dead = _closed_port()
    chain = ProxyChain(_Cfg(["tor", "direct"]))
    chain.get_socks_url = (  # type: ignore[method-assign]
        lambda lane=None: f"socks5://127.0.0.1:{dead}"
        if (lane or chain.current_lane) == Lane.TOR
        else None
    )
    proxy = ZenProxy("127.0.0.1", 0, chain, _noop_guard)
    await proxy.start()
    try:
        head, body = await _connect_and_ping(proxy.port, f"127.0.0.1:{up}")
        assert head.startswith(b"HTTP/1.1 200")
        assert body == b"ECHO:ping"
        assert chain._statuses[Lane.TOR].fail_count == 1
    finally:
        await proxy.stop()
        srv.close()


async def test_connect_all_lanes_down_returns_502() -> None:
    from opencode_unlimited.config import OCUConfig

    cfg = OCUConfig(lanes_priority=["direct"], enable_warp=False, enable_tor=False,
                    enable_clean_endpoints=False)
    proxy = ZenProxy("127.0.0.1", 0, ProxyChain(cfg), _noop_guard)
    await proxy.start()
    try:
        head, _ = await _connect_and_ping(proxy.port, f"127.0.0.1:{_closed_port()}")
        assert head.startswith(b"HTTP/1.1 502")
    finally:
        await proxy.stop()


async def test_connect_bad_target_returns_400() -> None:
    proxy = ZenProxy("127.0.0.1", 0, ProxyChain(_Cfg(["direct"])), _noop_guard)
    await proxy.start()
    try:
        head, _ = await _connect_and_ping(proxy.port, "host:notaport")
        assert head.startswith(b"HTTP/1.1 400")
    finally:
        await proxy.stop()


@pytest.mark.parametrize(
    "target,expected",
    [
        ("example.com:443", ("example.com", 443)),
        ("example.com", ("example.com", 443)),
        ("[::1]:8443", ("::1", 8443)),
        ("[::1]", ("::1", 443)),
        ("example.com:0", None),
        ("example.com:99999", None),
        (":443", None),
        ("[::1", None),
    ],
)
def test_split_host_port(target: str, expected: tuple[str, int] | None) -> None:
    assert split_host_port(target) == expected


# ---------------------------------------------------------------------------
# Plain HTTP forwarding
# ---------------------------------------------------------------------------


async def _http_upstream(app: web.Application) -> tuple[web.AppRunner, int]:
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    return runner, site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]


async def test_streaming_response_is_not_buffered() -> None:
    """SSE chunks must reach the client as they are produced."""

    async def sse(request: web.Request) -> web.StreamResponse:
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        await resp.write(b"data: 1\n\n")
        await asyncio.sleep(1.0)
        await resp.write(b"data: 2\n\n")
        await resp.write_eof()
        return resp

    app = web.Application()
    app.router.add_get("/sse", sse)
    runner, up = await _http_upstream(app)
    proxy = ZenProxy("127.0.0.1", 0, ProxyChain(_Cfg(["direct"])), _noop_guard)
    await proxy.start()
    try:
        async with httpx.AsyncClient(proxy=f"http://127.0.0.1:{proxy.port}") as client:
            start = time.monotonic()
            async with client.stream("GET", f"http://127.0.0.1:{up}/sse") as resp:
                it = resp.aiter_bytes()
                first = await it.__anext__()
                first_at = time.monotonic() - start
                rest = b"".join([c async for c in it])
        assert first.startswith(b"data: 1")
        assert first_at < 0.8, f"first chunk took {first_at:.2f}s; response was buffered"
        assert b"data: 2" in first + rest
    finally:
        await proxy.stop()
        await runner.cleanup()


async def test_redirect_is_passed_through_not_followed() -> None:
    async def redirect(request: web.Request) -> web.Response:
        return web.Response(status=302, headers={"Location": "/elsewhere"})

    app = web.Application()
    app.router.add_get("/r", redirect)
    runner, up = await _http_upstream(app)
    proxy = ZenProxy("127.0.0.1", 0, ProxyChain(_Cfg(["direct"])), _noop_guard)
    await proxy.start()
    try:
        async with httpx.AsyncClient(proxy=f"http://127.0.0.1:{proxy.port}") as client:
            resp = await client.get(f"http://127.0.0.1:{up}/r")
        assert resp.status_code == 302
        assert resp.headers["location"] == "/elsewhere"
    finally:
        await proxy.stop()
        await runner.cleanup()


async def test_post_body_and_keep_alive() -> None:
    async def echo(request: web.Request) -> web.Response:
        return web.Response(body=await request.read())

    app = web.Application()
    app.router.add_post("/echo", echo)
    runner, up = await _http_upstream(app)
    proxy = ZenProxy("127.0.0.1", 0, ProxyChain(_Cfg(["direct"])), _noop_guard)
    await proxy.start()
    try:
        async with httpx.AsyncClient(proxy=f"http://127.0.0.1:{proxy.port}") as client:
            r1 = await client.post(f"http://127.0.0.1:{up}/echo", content=b'{"a":1}')

            async def gen():
                yield b"chunk-1/"
                yield b"chunk-2"

            r2 = await client.post(f"http://127.0.0.1:{up}/echo", content=gen())
        assert r1.content == b'{"a":1}'
        assert r2.content == b"chunk-1/chunk-2"
    finally:
        await proxy.stop()
        await runner.cleanup()


async def test_identity_headers_are_stripped() -> None:
    async def headers(request: web.Request) -> web.Response:
        return web.json_response({k.lower(): v for k, v in request.headers.items()})

    app = web.Application()
    app.router.add_get("/h", headers)
    runner, up = await _http_upstream(app)
    proxy = ZenProxy("127.0.0.1", 0, ProxyChain(_Cfg(["direct"])), _noop_guard)
    await proxy.start()
    try:
        async with httpx.AsyncClient(proxy=f"http://127.0.0.1:{proxy.port}") as client:
            resp = await client.get(
                f"http://127.0.0.1:{up}/h",
                headers={"X-Forwarded-For": "10.0.0.1", "X-Keep": "yes"},
            )
        seen = resp.json()
        assert "x-forwarded-for" not in seen
        assert seen["x-keep"] == "yes"
    finally:
        await proxy.stop()
        await runner.cleanup()


async def test_origin_form_request_is_rejected() -> None:
    proxy = ZenProxy("127.0.0.1", 0, ProxyChain(_Cfg(["direct"])), _noop_guard)
    await proxy.start()
    try:
        r, w = await asyncio.open_connection("127.0.0.1", proxy.port)
        w.write(b"GET /x HTTP/1.1\r\nHost: localhost\r\n\r\n")
        await w.drain()
        head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 5)
        w.close()
        assert head.startswith(b"HTTP/1.1 400")
    finally:
        await proxy.stop()
