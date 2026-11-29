"""
daemon.py - Background service stack runner & cross-platform daemon spawner.

Runs ZenProxy, ZenGuard, AutoResume, TorManager, WarpKeeper, and optional
dashboard together in a single async event loop, and provides helpers to
spawn the stack as a detached background process on Windows, macOS, and Linux.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import os
import socket
import subprocess
import sys
import threading
import time
from typing import Optional

from opencode_unlimited.config import OCUConfig
from opencode_unlimited.constants import CONFIG_DIR, LOG_FILE, PID_FILE

logger = logging.getLogger(__name__)


def is_port_open(host: str, port: int, timeout: float = 0.5) -> bool:
    """Return True if a TCP connection to (host, port) succeeds."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def wait_for_port(host: str, port: int, timeout: float = 10.0) -> bool:
    """Poll until (host, port) accepts TCP connections or timeout expires."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if is_port_open(host, port, timeout=0.3):
            return True
        time.sleep(0.2)
    return False


async def run_stack(
    cfg: OCUConfig,
    *,
    dashboard: bool = False,
    stop_event: Optional[asyncio.Event] = None,
) -> None:
    """
    Start and run the full opencode-unlimited service stack:
    - WarpKeeper (if enable_warp and warp-cli is available)
    - TorManager (if enable_tor and tor is available)
    - ProxyChain
    - AutoResume + background state watcher
    - ZenGuard (429 monitor + rotation trigger)
    - ZenProxy (local HTTP/HTTPS proxy)
    - Optional FastAPI dashboard
    """
    from opencode_unlimited.egress.tor_manager import TorManager
    from opencode_unlimited.egress.warp_keeper import WarpKeeper
    from opencode_unlimited.guards.auto_resume import AutoResume
    from opencode_unlimited.guards.zen_guard import ZenGuard
    from opencode_unlimited.pool.account_pool import AccountPool
    from opencode_unlimited.proxy.proxy_chain import Lane, ProxyChain
    from opencode_unlimited.proxy.zen_proxy import ZenProxy

    proxy_chain = ProxyChain(cfg)
    account_pool = AccountPool()
    auto_resume = AutoResume(cfg)
    zen_guard = ZenGuard(proxy_chain, auto_resume_handler=auto_resume.resume)

    tor_manager: Optional[TorManager] = None
    warp_keeper: Optional[WarpKeeper] = None

    if cfg.enable_warp:
        wk = WarpKeeper()
        if wk.is_available():
            try:
                if await wk.connect():
                    warp_keeper = wk
                else:
                    logger.warning("WARP did not connect")
            except Exception as exc:
                logger.warning("WARP failed to start: %s", exc)
        else:
            logger.info("warp-cli not installed; skipping WARP startup")

    if cfg.enable_tor:
        tm = TorManager()
        # start() also reuses a Tor that is already listening on the SOCKS
        # port, so it is attempted even when no tor binary is installed.
        try:
            if await tm.start():
                tor_manager = tm
            else:
                logger.warning("Tor is not available; run `ocu tor install`")
        except Exception as exc:
            logger.warning("Tor failed to start: %s", exc)

    # A lane whose SOCKS server isn't running would fail every request and
    # add a connect timeout to each one, so take it out of rotation.
    if warp_keeper is None:
        proxy_chain.disable_lane(Lane.WARP)
    if tor_manager is None:
        proxy_chain.disable_lane(Lane.TOR)

    if dashboard:
        from opencode_unlimited.dashboard.server import create_app, run_dashboard

        dash_app = create_app(proxy_chain, zen_guard, account_pool, cfg)
        t = threading.Thread(
            target=run_dashboard,
            args=(dash_app, cfg.dashboard_port),
            daemon=True,
        )
        t.start()
        logger.info("Dashboard started on http://127.0.0.1:%d", cfg.dashboard_port)

    proxy = ZenProxy(
        host="127.0.0.1",
        port=cfg.proxy_port,
        proxy_chain=proxy_chain,
        zen_guard_callback=functools.partial(zen_guard.on_rate_limit, rotate=False),
    )
    await proxy.start()

    watcher_task = asyncio.create_task(auto_resume.watch_opencode_state())

    evt = stop_event or asyncio.Event()
    try:
        await evt.wait()
    except asyncio.CancelledError:
        pass
    finally:
        watcher_task.cancel()
        try:
            await watcher_task
        except asyncio.CancelledError:
            pass
        await proxy.stop()
        if tor_manager is not None:
            await tor_manager.stop()
        if warp_keeper is not None:
            logger.debug("Leaving WARP connection state as-is on shutdown")


def spawn_background_daemon(
    proxy_port: int,
    *,
    no_warp: bool = False,
    no_tor: bool = False,
    dashboard: bool = False,
    verbose: bool = False,
    startup_timeout: float = 330.0,
) -> int:
    """
    Spawn `ocu` proxy stack as a detached background process (cross-platform).
    Returns the child PID once the proxy port is listening.
    """
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)

    cmd = [
        sys.executable,
        "-m",
        "opencode_unlimited",
        "_serve",
        "--proxy-port",
        str(proxy_port),
    ]
    if no_warp:
        cmd.append("--no-warp")
    if no_tor:
        cmd.append("--no-tor")
    if dashboard:
        cmd.append("--dashboard")
    if verbose:
        cmd.append("--verbose")

    log_fh = open(LOG_FILE, "a", encoding="utf-8")

    popen_kwargs: dict = {
        "stdin": subprocess.DEVNULL,
        "stdout": log_fh,
        "stderr": log_fh,
        "close_fds": True,
    }

    if sys.platform == "win32":
        creationflags = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        )
        popen_kwargs["creationflags"] = creationflags
    else:
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(cmd, **popen_kwargs)
    log_fh.close()

    # The proxy port opens only after Tor/WARP startup, and a cold Tor
    # bootstrap can take minutes (TorManager caps it at 300s).
    deadline = time.monotonic() + startup_timeout
    while not is_port_open("127.0.0.1", proxy_port, timeout=0.3):
        if proc.poll() is not None:
            raise RuntimeError(
                f"ocu daemon exited with code {proc.returncode} during startup; see {LOG_FILE}"
            )
        if time.monotonic() > deadline:
            raise RuntimeError(
                f"ocu daemon did not open port {proxy_port} within {startup_timeout:.0f}s; see {LOG_FILE}"
            )
        time.sleep(0.25)
    # The daemon writes its own PID. On Windows venvs, proc.pid is the venv
    # launcher, not the interpreter that actually runs the proxy.
    try:
        return int(PID_FILE.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return proc.pid
