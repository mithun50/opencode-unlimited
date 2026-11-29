"""
Regression tests for ZenProxy request forwarding and 429 handling.

These use a real local aiohttp "upstream" server and a real ZenProxy, so they
exercise the actual httpx call path (no mocking of httpx).
"""

from __future__ import annotations

import httpx
import pytest
from aiohttp import web

from opencode_unlimited.guards.zen_guard import ZenGuard
from opencode_unlimited.proxy.proxy_chain import Lane, ProxyChain
from opencode_unlimited.proxy.zen_proxy import ZenProxy


class _Cfg:
    lanes_priority = ["direct"]


async def _start_upstream(handler) -> tuple[web.AppRunner, int]:
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", handler)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    return runner, port


async def _start_proxy(chain: ProxyChain, guard_cb) -> tuple[ZenProxy, int]:
    proxy = ZenProxy("127.0.0.1", 0, chain, guard_cb)
    await proxy.start()
    return proxy, proxy.port


async def test_plain_http_is_forwarded_on_direct_lane() -> None:
    """Regression: httpx 0.28 removed the `proxies=` kwarg, so every request crashed."""

    async def upstream(request: web.Request) -> web.Response:
        return web.Response(text="hello", headers={"X-Seen-Path": request.path})

    runner, up_port = await _start_upstream(upstream)
    chain = ProxyChain(_Cfg())
    assert chain.current_lane == Lane.DIRECT

    async def guard_cb(**_: object) -> None:
        return None

    proxy, port = await _start_proxy(chain, guard_cb)
    try:
        async with httpx.AsyncClient(proxy=f"http://127.0.0.1:{port}") as client:
            resp = await client.get(f"http://127.0.0.1:{up_port}/v1/ping")
        assert resp.status_code == 200
        assert resp.text == "hello"
    finally:
        await proxy.stop()
        await runner.cleanup()


async def test_429_calls_guard_with_arguments_and_retries() -> None:
    """Regression: proxy called the guard with no args, but ZenGuard requires them."""
    calls = {"n": 0}

    async def upstream(request: web.Request) -> web.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return web.Response(status=429, headers={"Retry-After": "7"})
        return web.Response(text="ok")

    runner, up_port = await _start_upstream(upstream)
    chain = ProxyChain(_Cfg())
    guard = ZenGuard(chain)
    chain.get_socks_url = lambda lane=None: None  # type: ignore[method-assign]
    seen: dict[str, object] = {}

    async def guard_cb(**kwargs: object) -> None:
        seen.update(kwargs)
        await guard.on_rate_limit(rotate=False, **kwargs)  # type: ignore[arg-type]

    proxy, port = await _start_proxy(chain, guard_cb)
    try:
        async with httpx.AsyncClient(proxy=f"http://127.0.0.1:{port}") as client:
            resp = await client.get(f"http://127.0.0.1:{up_port}/v1/chat")
        assert resp.status_code == 200
        assert calls["n"] == 2
        assert seen["lane"] == "direct"
        assert seen["retry_after"] == 7
        assert str(up_port) in str(seen["url"])
        assert len(guard.get_events()) == 1
    finally:
        await proxy.stop()
        await runner.cleanup()


async def test_single_429_rotates_exactly_one_lane() -> None:
    """Regression: both ZenProxy and ZenGuard rotated, skipping a lane per 429."""
    chain = ProxyChain(type("C", (), {"lanes_priority": ["direct", "warp", "tor"]})())
    guard = ZenGuard(chain)
    start = chain.current_lane
    assert start == Lane.DIRECT

    hits = {"n": 0}

    async def upstream(request: web.Request) -> web.Response:
        hits["n"] += 1
        return web.Response(status=429) if hits["n"] == 1 else web.Response(text="ok")

    runner, up_port = await _start_upstream(upstream)

    # Make the second lane reachable without a real SOCKS server.
    chain.get_socks_url = lambda lane=None: None  # type: ignore[method-assign]

    async def guard_cb(**kwargs: object) -> None:
        await guard.on_rate_limit(rotate=False, **kwargs)  # type: ignore[arg-type]

    proxy, port = await _start_proxy(chain, guard_cb)
    try:
        async with httpx.AsyncClient(proxy=f"http://127.0.0.1:{port}") as client:
            await client.get(f"http://127.0.0.1:{up_port}/x")
        assert chain.current_lane == Lane.WARP
    finally:
        await proxy.stop()
        await runner.cleanup()


@pytest.mark.parametrize("value,expected", [("7", 7), ("abc", None), (None, None), ("-3", None)])
def test_parse_retry_after(value: str | None, expected: int | None) -> None:
    from opencode_unlimited.proxy.zen_proxy import parse_retry_after

    assert parse_retry_after(value) == expected
