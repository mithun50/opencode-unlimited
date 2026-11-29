"""
End-to-end network-flow tests, all on localhost:

    client --(HTTP / CONNECT)--> ZenProxy --(direct | SOCKS5 lane)--> fake API

* Real TLS inside CONNECT tunnels (throwaway CA from ``trustme``).
* Two fake SOCKS5 egress lanes. A lane can be "rate-limited" by sending its
  traffic to an upstream that always answers 429, which models one egress IP
  hitting a per-IP limit.
* The guard is wired exactly as in ``daemon.run_stack``.
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import json
import os
import socket
import ssl
import time
from dataclasses import dataclass, field

import httpx
import pytest
import trustme
from aiohttp import web

from opencode_unlimited.config import OCUConfig
from opencode_unlimited.guards.zen_guard import ZenGuard
from opencode_unlimited.proxy.proxy_chain import Lane, ProxyChain
from opencode_unlimited.proxy.zen_proxy import ZenProxy

BIG = os.urandom(5 * 1024 * 1024)

# ---------------------------------------------------------------------------
# Fixtures: TLS, fake API, fake SOCKS lanes
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def ca() -> trustme.CA:
    return trustme.CA()


@pytest.fixture()
def server_ssl(ca: trustme.CA) -> ssl.SSLContext:
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ca.issue_cert("localhost", "127.0.0.1").configure_cert(ctx)
    return ctx


@pytest.fixture()
def client_ssl(ca: trustme.CA) -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ca.configure_trust(ctx)
    return ctx


@dataclass
class Api:
    port: int
    runner: web.AppRunner
    hits: list[str] = field(default_factory=list)


async def _start_api(ssl_ctx: ssl.SSLContext | None, *, always_429: bool = False) -> Api:
    api: Api

    async def chat(request: web.Request) -> web.StreamResponse:
        api.hits.append(request.path)
        body = await request.json()
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        for i in range(3):
            payload = {"i": i, "model": body.get("model")}
            await resp.write(f"data: {json.dumps(payload)}\n\n".encode())
            await asyncio.sleep(0.4)
        await resp.write(b"data: [DONE]\n\n")
        await resp.write_eof()
        return resp

    async def big(request: web.Request) -> web.Response:
        api.hits.append(request.path)
        return web.Response(body=BIG)

    async def upload(request: web.Request) -> web.Response:
        api.hits.append(request.path)
        data = await request.read()
        return web.json_response({"len": len(data), "sha": hashlib.sha256(data).hexdigest()})

    async def ok(request: web.Request) -> web.Response:
        api.hits.append(request.path)
        return web.json_response({"ok": True})

    @web.middleware
    async def limiter(request: web.Request, handler):
        if always_429:
            api.hits.append(request.path)
            return web.Response(status=429, headers={"Retry-After": "30"}, text="rate limited")
        return await handler(request)

    app = web.Application(middlewares=[limiter], client_max_size=64 * 1024 * 1024)
    app.router.add_post("/v1/chat/completions", chat)
    app.router.add_get("/big", big)
    app.router.add_post("/upload", upload)
    app.router.add_get("/ok", ok)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=ssl_ctx)
    await site.start()
    api = Api(site._server.sockets[0].getsockname()[1], runner)  # type: ignore[union-attr]
    return api


class FakeSocks:
    """No-auth SOCKS5 server. ``redirect_port`` sends every CONNECT to that local port."""

    def __init__(self, redirect_port: int | None = None) -> None:
        self.redirect_port = redirect_port
        self.destinations: list[tuple[str, int]] = []
        self.server: asyncio.AbstractServer | None = None
        self.port = 0

    async def start(self) -> FakeSocks:
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    @property
    def url(self) -> str:
        return f"socks5://127.0.0.1:{self.port}"

    async def close(self) -> None:
        if self.server:
            self.server.close()

    async def _handle(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        try:
            ver, n = await r.readexactly(2)
            await r.readexactly(n)
            w.write(b"\x05\x00")
            _, _, _, atyp = await r.readexactly(4)
            if atyp == 0x01:
                host = socket.inet_ntoa(await r.readexactly(4))
            elif atyp == 0x03:
                host = (await r.readexactly((await r.readexactly(1))[0])).decode()
            else:
                host = socket.inet_ntop(socket.AF_INET6, await r.readexactly(16))
            port = int.from_bytes(await r.readexactly(2), "big")
            self.destinations.append((host, port))
            up_r, up_w = await asyncio.open_connection(
                "127.0.0.1" if self.redirect_port else host, self.redirect_port or port
            )
            w.write(b"\x05\x00\x00\x01" + bytes(6))
            await w.drain()

            async def pipe(a: asyncio.StreamReader, b: asyncio.StreamWriter) -> None:
                try:
                    while data := await a.read(65536):
                        b.write(data)
                        await b.drain()
                finally:
                    if b.can_write_eof():
                        b.write_eof()

            await asyncio.gather(pipe(r, up_w), pipe(up_r, w), return_exceptions=True)
            up_w.close()
        except Exception:  # noqa: BLE001
            pass
        finally:
            w.close()


def _chain(lane_urls: dict[Lane, str | None], order: list[str]) -> ProxyChain:
    chain = ProxyChain(
        OCUConfig(lanes_priority=order, enable_clean_endpoints=False)
    )
    chain.get_socks_url = lambda lane=None: lane_urls.get(lane or chain.current_lane)  # type: ignore[method-assign]
    return chain


async def _proxy(chain: ProxyChain) -> tuple[ZenProxy, ZenGuard]:
    guard = ZenGuard(chain)
    proxy = ZenProxy("127.0.0.1", 0, chain, functools.partial(guard.on_rate_limit, rotate=False))
    await proxy.start()
    return proxy, guard


@functools.lru_cache(maxsize=1)
def _public_ca_ctx() -> ssl.SSLContext:
    from opencode_unlimited.proxy.zen_proxy import _default_ssl_context

    return _default_ssl_context()


def _client(proxy: ZenProxy, verify: ssl.SSLContext | bool = True, **kw) -> httpx.AsyncClient:
    if verify is True:
        verify = _public_ca_ctx()
    return httpx.AsyncClient(
        proxy=f"http://127.0.0.1:{proxy.port}", verify=verify, timeout=30, trust_env=False, **kw
    )


# ---------------------------------------------------------------------------
# HTTPS through CONNECT
# ---------------------------------------------------------------------------


async def test_https_sse_streams_through_tunnel(server_ssl, client_ssl) -> None:
    """OpenCode-style request: HTTPS POST with a streamed SSE reply."""
    api = await _start_api(server_ssl)
    proxy, _ = await _proxy(_chain({}, ["direct"]))
    try:
        async with _client(proxy, client_ssl) as c:
            t0 = time.monotonic()
            arrivals: list[float] = []
            events: list[str] = []
            async with c.stream(
                "POST",
                f"https://localhost:{api.port}/v1/chat/completions",
                json={"model": "test-model", "stream": True},
            ) as resp:
                assert resp.status_code == 200
                async for line in resp.aiter_lines():
                    if line.startswith("data: "):
                        events.append(line[6:])
                        arrivals.append(time.monotonic() - t0)
        assert events[-1] == "[DONE]"
        assert [json.loads(e)["i"] for e in events[:-1]] == [0, 1, 2]
        # Server spaces events 0.4s apart (1.2s total). A buffered tunnel would
        # deliver them together, so measure spread, not absolute connect time.
        spread = arrivals[-1] - arrivals[0]
        assert spread > 0.8, f"events arrived together ({spread:.2f}s spread): stream was buffered"
    finally:
        await proxy.stop()
        await api.runner.cleanup()


async def test_https_via_socks_lane(server_ssl, client_ssl) -> None:
    api = await _start_api(server_ssl)
    lane = await FakeSocks().start()
    proxy, _ = await _proxy(_chain({Lane.WARP: lane.url}, ["warp", "direct"]))
    try:
        async with _client(proxy, client_ssl) as c:
            r = await c.get(f"https://localhost:{api.port}/ok")
        assert r.json() == {"ok": True}
        assert lane.destinations == [("localhost", api.port)]  # hostname sent, DNS at the lane
    finally:
        await proxy.stop()
        await lane.close()
        await api.runner.cleanup()


async def test_tls_certificate_is_end_to_end(server_ssl) -> None:
    """The proxy must not terminate TLS: a client that doesn't trust the CA must fail."""
    api = await _start_api(server_ssl)
    proxy, _ = await _proxy(_chain({}, ["direct"]))
    try:
        async with _client(proxy, True) as c:
            with pytest.raises(httpx.ConnectError):
                await c.get(f"https://localhost:{api.port}/ok")
    finally:
        await proxy.stop()
        await api.runner.cleanup()


@pytest.mark.parametrize("tls", [True, False])
async def test_large_upload_and_download(tls: bool, server_ssl, client_ssl) -> None:
    api = await _start_api(server_ssl if tls else None)
    proxy, _ = await _proxy(_chain({}, ["direct"]))
    scheme = "https" if tls else "http"
    host = "localhost" if tls else "127.0.0.1"
    try:
        async with _client(proxy, client_ssl) as c:
            down = await c.get(f"{scheme}://{host}:{api.port}/big")
            up = await c.post(f"{scheme}://{host}:{api.port}/upload", content=BIG)
        assert hashlib.sha256(down.content).digest() == hashlib.sha256(BIG).digest()
        assert up.json() == {"len": len(BIG), "sha": hashlib.sha256(BIG).hexdigest()}
    finally:
        await proxy.stop()
        await api.runner.cleanup()


async def test_concurrent_requests(server_ssl, client_ssl) -> None:
    https_api = await _start_api(server_ssl)
    http_api = await _start_api(None)
    proxy, _ = await _proxy(_chain({}, ["direct"]))
    try:
        limits = httpx.Limits(max_connections=50, max_keepalive_connections=0)
        async with _client(proxy, client_ssl, limits=limits) as c:
            reqs = [c.get(f"https://localhost:{https_api.port}/ok") for _ in range(40)]
            reqs += [c.get(f"http://127.0.0.1:{http_api.port}/ok") for _ in range(40)]
            results = await asyncio.gather(*reqs)
        assert [r.status_code for r in results] == [200] * 80
        assert len(https_api.hits) == 40 and len(http_api.hits) == 40
    finally:
        await proxy.stop()
        await https_api.runner.cleanup()
        await http_api.runner.cleanup()


# ---------------------------------------------------------------------------
# Rate limiting and lane rotation
# ---------------------------------------------------------------------------


async def test_429_on_one_lane_rotates_and_sticks() -> None:
    """
    Lane WARP's egress is rate-limited; lane TOR's is fine.
    First request: 429 on WARP -> guard event -> rotate -> retry on TOR -> 200.
    Later requests stay on TOR and never touch the limited egress again.
    """
    limited = await _start_api(None, always_429=True)
    healthy = await _start_api(None)
    warp = await FakeSocks(redirect_port=limited.port).start()
    tor = await FakeSocks(redirect_port=healthy.port).start()
    chain = _chain({Lane.WARP: warp.url, Lane.TOR: tor.url}, ["warp", "tor", "direct"])
    proxy, guard = await _proxy(chain)
    try:
        async with _client(proxy) as c:
            first = await c.get("http://api.example.test/ok")
            rest = [await c.get("http://api.example.test/ok") for _ in range(4)]
        assert first.status_code == 200
        assert all(r.status_code == 200 for r in rest)
        assert chain.current_lane == Lane.TOR
        assert len(limited.hits) == 1  # only the first attempt hit the limited egress
        assert len(healthy.hits) == 5
        events = guard.get_events()
        assert len(events) == 1
        assert (events[0].lane, events[0].retry_after) == ("warp", 30)
        assert "api.example.test" in events[0].url
    finally:
        await proxy.stop()
        for s in (warp, tor):
            await s.close()
        await limited.runner.cleanup()
        await healthy.runner.cleanup()


async def test_429_on_every_lane_reaches_client() -> None:
    """If the retry is limited too, the client gets the 429 (with Retry-After) instead of a hang."""
    limited = await _start_api(None, always_429=True)
    a = await FakeSocks(redirect_port=limited.port).start()
    b = await FakeSocks(redirect_port=limited.port).start()
    chain = _chain({Lane.WARP: a.url, Lane.TOR: b.url}, ["warp", "tor", "direct"])
    proxy, guard = await _proxy(chain)
    try:
        async with _client(proxy) as c:
            r = await c.get("http://api.example.test/ok")
        assert r.status_code == 429
        assert r.headers["retry-after"] == "30"
        assert len(limited.hits) == 2  # first attempt + exactly one retry
        assert len(guard.get_events()) == 1
    finally:
        await proxy.stop()
        await a.close()
        await b.close()
        await limited.runner.cleanup()


async def test_429_inside_https_tunnel_is_invisible_to_proxy(server_ssl, client_ssl) -> None:
    """
    Documents a limitation: HTTPS is end-to-end encrypted, so a 429 inside a
    CONNECT tunnel reaches the client untouched and does not rotate the lane.
    """
    limited = await _start_api(server_ssl, always_429=True)
    proxy, guard = await _proxy(_chain({}, ["direct", "warp"]))
    try:
        async with _client(proxy, client_ssl) as c:
            r = await c.get(f"https://localhost:{limited.port}/ok")
        assert r.status_code == 429
        assert guard.get_events() == []
        assert proxy._chain.current_lane == Lane.DIRECT
    finally:
        await proxy.stop()
        await limited.runner.cleanup()


async def test_lane_dies_mid_session_fails_over(server_ssl, client_ssl) -> None:
    api = await _start_api(server_ssl)
    warp = await FakeSocks().start()
    tor = await FakeSocks().start()
    chain = _chain({Lane.WARP: warp.url, Lane.TOR: tor.url}, ["warp", "tor", "direct"])
    proxy, _ = await _proxy(chain)
    try:
        limits = httpx.Limits(max_keepalive_connections=0)
        async with _client(proxy, client_ssl, limits=limits) as c:
            assert (await c.get(f"https://localhost:{api.port}/ok")).status_code == 200
            await warp.close()  # WARP egress goes away
            assert (await c.get(f"https://localhost:{api.port}/ok")).status_code == 200
        assert len(warp.destinations) == 1
        assert len(tor.destinations) == 1
        assert chain._statuses[Lane.WARP].fail_count == 1
    finally:
        await proxy.stop()
        await tor.close()
        await api.runner.cleanup()


# ---------------------------------------------------------------------------
# Robustness
# ---------------------------------------------------------------------------


async def test_client_disconnect_mid_stream_does_not_leak(server_ssl, client_ssl) -> None:
    api = await _start_api(None)
    proxy, _ = await _proxy(_chain({}, ["direct"]))
    try:
        async with _client(proxy) as c:
            async with c.stream(
                "POST", f"http://127.0.0.1:{api.port}/v1/chat/completions", json={"model": "m"}
            ) as resp:
                async for _ in resp.aiter_bytes():
                    break  # client hangs up after the first event
        for _ in range(50):
            if not proxy._connections:
                break
            await asyncio.sleep(0.1)
        assert not proxy._connections, "proxy kept a dead client connection open"
        async with _client(proxy) as c:
            assert (await c.get(f"http://127.0.0.1:{api.port}/ok")).status_code == 200
    finally:
        await proxy.stop()
        await api.runner.cleanup()


async def test_malformed_requests_get_errors_not_crashes() -> None:
    proxy, _ = await _proxy(_chain({}, ["direct"]))
    try:
        for raw in (
            b"garbage\r\n\r\n",
            b"GET http://x/ HTTP/1.1\r\nbad header line\r\n\r\n",
            b"POST http://127.0.0.1:1/ HTTP/1.1\r\nContent-Length: -5\r\n\r\n",
            b"POST http://127.0.0.1:1/ HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\nzz\r\n",
            b"GET http://x/ HTTP/1.1\r\nX: " + b"a" * 70000 + b"\r\n\r\n",
        ):
            r, w = await asyncio.open_connection("127.0.0.1", proxy.port)
            w.write(raw)
            await w.drain()
            head = await asyncio.wait_for(r.read(200), 5)
            w.close()
            assert head.split(b" ")[1] in {b"400", b"431"}, (raw[:40], head)
        # Still serving afterwards.
        r, w = await asyncio.open_connection("127.0.0.1", proxy.port)
        w.write(b"GET /x HTTP/1.1\r\n\r\n")
        await w.drain()
        assert (await asyncio.wait_for(r.read(50), 5)).startswith(b"HTTP/1.1 400")
        w.close()
    finally:
        await proxy.stop()


async def test_run_stack_serves_and_stops_cleanly(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """The real daemon wiring (no Tor/WARP): start, proxy a request, stop."""
    import opencode_unlimited.daemon as daemon
    import opencode_unlimited.pool.account_pool as pool

    monkeypatch.setattr(pool, "ACCOUNTS_FILE", tmp_path / "accounts.json")
    api = await _start_api(None)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    cfg = OCUConfig(proxy_port=port, enable_tor=False, enable_warp=False, auto_resume=False)
    stop = asyncio.Event()
    task = asyncio.create_task(daemon.run_stack(cfg, stop_event=stop))
    try:
        for _ in range(100):
            if daemon.is_port_open("127.0.0.1", port):
                break
            await asyncio.sleep(0.05)
        async with httpx.AsyncClient(proxy=f"http://127.0.0.1:{port}", trust_env=False) as c:
            assert (await c.get(f"http://127.0.0.1:{api.port}/ok")).json() == {"ok": True}
    finally:
        stop.set()
        await asyncio.wait_for(task, 10)
        await api.runner.cleanup()
    assert not daemon.is_port_open("127.0.0.1", port)


async def test_auto_resume_not_triggered_by_missing_health_port(tmp_path, monkeypatch) -> None:
    """Regression: unreachable health ports + an existing OpenCode dir counted as 'locked out'."""
    import opencode_unlimited.guards.auto_resume as ar

    (tmp_path / "opencode").mkdir()
    monkeypatch.setattr(ar, "_opencode_cache_dirs", lambda: [tmp_path / "opencode"])

    async def unreachable(self) -> bool:
        return False

    monkeypatch.setattr(ar.AutoResume, "_ping_health_endpoints", unreachable)
    assert await ar.AutoResume(OCUConfig()).is_locked_out() is False
