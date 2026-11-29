"""
auto_resume.py - Session auto-resume for opencode-unlimited.

Detects when OpenCode has been locked out (rate-limited / session expired)
and attempts to restore the session automatically.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from pathlib import Path
from typing import List, Optional

import httpx
from rich.console import Console
from rich.panel import Panel

logger = logging.getLogger(__name__)
console = Console(stderr=True)

# ---------------------------------------------------------------------------
# Platform-aware lockout paths
# ---------------------------------------------------------------------------

def _opencode_cache_dirs() -> List[Path]:
    """Return candidate OpenCode config/cache directories for the current OS."""
    dirs: List[Path] = []

    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA") or os.path.expanduser("~\\AppData\\Roaming")
        localappdata = os.environ.get("LOCALAPPDATA") or os.path.expanduser(
            "~\\AppData\\Local"
        )
        dirs += [
            Path(appdata) / "opencode",
            Path(localappdata) / "opencode",
        ]
    elif sys.platform == "darwin":
        home = Path.home()
        dirs += [
            home / "Library" / "Application Support" / "opencode",
            home / ".config" / "opencode",
            home / ".opencode",
        ]
    else:
        # Linux / other POSIX
        xdg_config = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
        xdg_cache = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
        dirs += [
            Path(xdg_config) / "opencode",
            Path(xdg_cache) / "opencode",
            Path.home() / ".opencode",
        ]

    return dirs


# Filenames that may indicate a locked-out / stale session state.
_LOCKOUT_FILENAMES = [
    "lockout",
    "lockout.json",
    "session.lock",
    "rate_limit.json",
    "auth.lock",
    ".session_locked",
    "opencode.lock",
]

# Local health / status endpoints that OpenCode Desktop or CLI may expose.
_HEALTH_ENDPOINTS = [
    "http://127.0.0.1:3000/api/health",
    "http://127.0.0.1:3000/health",
    "http://localhost:3000/api/health",
    "http://localhost:3000/health",
    "http://127.0.0.1:7979/health",
]

# How often (seconds) watch_opencode_state polls for lockout conditions.
_POLL_INTERVAL_SECONDS = 30


# ---------------------------------------------------------------------------
# AutoResume
# ---------------------------------------------------------------------------


class AutoResume:
    """
    Detects and clears OpenCode session lockout conditions, then signals the
    local OpenCode process to resume normal operation.
    """

    def __init__(self, config) -> None:
        """
        Parameters
        ----------
        config:
            An ``OCUConfig`` instance (or any object with an ``auto_resume``
            bool attribute).  When ``config.auto_resume`` is *False*, all
            active methods are no-ops.
        """
        self._config = config
        self._last_resume_at: Optional[float] = None

    # ------------------------------------------------------------------
    # Public async API
    # ------------------------------------------------------------------

    async def resume(self) -> bool:
        """
        Attempt to resume the OpenCode session.

        Steps
        -----
        1. Clear local lockout / cache files.
        2. Send a request to the local OpenCode health/resume endpoint.
        3. Log the outcome with a rich panel.

        Returns
        -------
        bool
            ``True`` if at least the cache was cleared and/or the endpoint
            responded successfully; ``False`` otherwise.
        """
        if not getattr(self._config, "auto_resume", True):
            logger.debug("auto_resume is disabled in config; skipping resume()")
            return False

        logger.info("AutoResume.resume() triggered")
        success = False

        # Step 1: Clear lockout files
        cleared = self.clear_lockout_cache()

        # Step 2: Ping health endpoint
        endpoint_ok = await self._ping_health_endpoints()

        success = cleared or endpoint_ok
        import time
        self._last_resume_at = time.monotonic()

        # Step 3: Rich output
        status_color = "green" if success else "yellow"
        status_text = "SUCCESS" if success else "PARTIAL / NO RESPONSE"
        panel_body = (
            f"[bold]Cleared lockout files:[/] {cleared}\n"
            f"[bold]Health endpoint OK:[/]    {endpoint_ok}\n"
            f"[bold]Overall status:[/]        [{status_color}]{status_text}[/]"
        )
        console.print(
            Panel(
                panel_body,
                title="[bold cyan]AutoResume - Session Restore[/]",
                border_style="cyan",
                expand=False,
            )
        )
        return success

    async def watch_opencode_state(self, poll_interval: float = _POLL_INTERVAL_SECONDS) -> None:
        """
        Poll OpenCode state indefinitely.

        When a lockout condition is detected, :meth:`resume` is called
        automatically.

        Parameters
        ----------
        poll_interval:
            Seconds between state checks.
        """
        logger.info(
            "AutoResume.watch_opencode_state() started (interval=%ss)", poll_interval
        )
        while True:
            try:
                locked = await self.is_locked_out()
                if locked:
                    logger.warning("Lockout condition detected, triggering resume()")
                    await self.resume()
                else:
                    logger.debug("OpenCode session healthy, no lockout detected")
            except Exception as exc:  # noqa: BLE001
                logger.error("watch_opencode_state error: %s", exc)

            await asyncio.sleep(poll_interval)

    def clear_lockout_cache(self) -> bool:
        """
        Delete known OpenCode cache / lockout files from all candidate
        directories on the current platform.

        Returns
        -------
        bool
            ``True`` if at least one file was deleted, ``False`` otherwise.
        """
        deleted_any = False
        for base_dir in _opencode_cache_dirs():
            if not base_dir.exists():
                continue
            for filename in _LOCKOUT_FILENAMES:
                target = base_dir / filename
                if target.exists():
                    try:
                        target.unlink()
                        logger.info("Deleted lockout file: %s", target)
                        deleted_any = True
                    except OSError as exc:
                        logger.warning("Could not delete %s: %s", target, exc)
        return deleted_any

    async def is_locked_out(self) -> bool:
        """
        Determine whether OpenCode is currently locked out.

        Heuristic
        ---------
        * Returns ``True`` when **any** lockout file exists in a candidate
          cache directory, OR the local health endpoint returns a non-2xx
          status (or is unreachable) AND the process appears to be running.

        Returns
        -------
        bool
        """
        # Check for lockout files first (fast, local).
        for base_dir in _opencode_cache_dirs():
            if not base_dir.exists():
                continue
            for filename in _LOCKOUT_FILENAMES:
                if (base_dir / filename).exists():
                    logger.debug(
                        "Lockout file found: %s/%s", base_dir, filename
                    )
                    return True

        # An unreachable local health endpoint is NOT treated as a lockout.
        # OpenCode doesn't serve those ports by default, so the old
        # "unreachable + OpenCode dir exists" rule was true on every poll and
        # triggered resume() (which deletes files) every 30 seconds.
        return False

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _ping_health_endpoints(self) -> bool:
        """
        Try each health endpoint in order; return ``True`` on the first 2xx.
        """
        async with httpx.AsyncClient(timeout=5.0) as client:
            for url in _HEALTH_ENDPOINTS:
                try:
                    resp = await client.get(url)
                    if resp.is_success:
                        logger.debug("Health endpoint OK: %s (%s)", url, resp.status_code)
                        return True
                    logger.debug(
                        "Health endpoint %s returned %s", url, resp.status_code
                    )
                except httpx.RequestError as exc:
                    logger.debug("Health endpoint %s unreachable: %s", url, exc)
        return False
