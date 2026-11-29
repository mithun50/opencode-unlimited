"""
warp_keeper.py - Cloudflare WARP manager for opencode-unlimited.

Manages warp-cli lifecycle: connect, disconnect, rotate, status.
Supports Windows and Linux warp-cli binary paths.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import sys
from typing import Any

from rich.console import Console

log = logging.getLogger(__name__)
console = Console()

# ---------------------------------------------------------------------------
# Platform-specific binary name
# ---------------------------------------------------------------------------
_WARP_BINARY_WINDOWS = "warp-cli.exe"
_WARP_BINARY_UNIX = "warp-cli"


def _warp_binary() -> str:
    """Return the platform-appropriate warp-cli binary name."""
    return _WARP_BINARY_WINDOWS if sys.platform == "win32" else _WARP_BINARY_UNIX


# ---------------------------------------------------------------------------
# WarpKeeper
# ---------------------------------------------------------------------------

class WarpKeeper:
    """Manages a Cloudflare WARP connection and exposes a local SOCKS5 proxy."""

    # Polling configuration
    _CONNECT_POLL_INTERVAL: float = 1.5
    _CONNECT_TIMEOUT: float = 30.0

    def __init__(self, socks_port: int = 40000) -> None:
        self.socks_port = socks_port
        self._binary = _warp_binary()
        log.debug("WarpKeeper initialised (socks_port=%d, binary=%s)", socks_port, self._binary)

    # ------------------------------------------------------------------
    # Public helpers
    # ------------------------------------------------------------------

    def is_available(self) -> bool:
        """Return True if warp-cli is found on PATH."""
        found = shutil.which(self._binary) is not None
        log.debug("warp-cli availability: %s", found)
        return found

    def get_socks_url(self) -> str:
        """Return the SOCKS5 URL that WARP exposes locally."""
        return f"socks5://127.0.0.1:{self.socks_port}"

    # ------------------------------------------------------------------
    # Async operations
    # ------------------------------------------------------------------

    async def connect(self) -> bool:
        """
        Issue `warp-cli connect` and poll until the daemon reports
        a connected state.  Returns True on success, False on timeout.
        """
        if not self.is_available():
            log.warning("warp-cli not found -- cannot connect")
            return False

        log.info("[bold cyan]WARP[/] Connecting...", extra={"markup": True})
        await self._run(self._binary, "connect")

        deadline = asyncio.get_event_loop().time() + self._CONNECT_TIMEOUT
        while asyncio.get_event_loop().time() < deadline:
            status = await self.get_status()
            if status.get("connected"):
                log.info(
                    "[bold green]WARP[/] Connected -- IP: %s",
                    status.get("ip", "unknown"),
                    extra={"markup": True},
                )
                return True
            await asyncio.sleep(self._CONNECT_POLL_INTERVAL)

        log.error("[bold red]WARP[/] Connection timed out after %.0fs", self._CONNECT_TIMEOUT, extra={"markup": True})
        return False

    async def disconnect(self) -> None:
        """Issue `warp-cli disconnect`."""
        if not self.is_available():
            log.warning("warp-cli not found -- cannot disconnect")
            return
        log.info("[bold cyan]WARP[/] Disconnecting...", extra={"markup": True})
        await self._run(self._binary, "disconnect")
        log.info("[bold yellow]WARP[/] Disconnected", extra={"markup": True})

    async def rotate(self) -> bool:
        """
        Disconnect then reconnect to obtain a new egress IP.
        Returns True if the reconnect succeeded.
        """
        log.info("[bold cyan]WARP[/] Rotating IP...", extra={"markup": True})
        await self.disconnect()
        # Short pause to let WARP release the tunnel
        await asyncio.sleep(2.0)
        return await self.connect()

    async def get_status(self) -> dict[str, Any]:
        """
        Return a dict with keys:
            connected (bool), ip (str | None), endpoint (str | None)
        Parses `warp-cli status` output.
        """
        if not self.is_available():
            return {"connected": False, "ip": None, "endpoint": None}

        stdout, _, returncode = await self._run(self._binary, "status", capture=True)
        if returncode != 0:
            return {"connected": False, "ip": None, "endpoint": None}

        return _parse_warp_status(stdout)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _run(
        self,
        *args: str,
        capture: bool = False,
    ) -> tuple[str, str, int]:
        """
        Run a subprocess using asyncio.create_subprocess_exec.

        Returns (stdout, stderr, returncode).
        When capture=False stdout/stderr are inherited and the tuple
        contains empty strings.
        """
        if capture:
            proc = await asyncio.create_subprocess_exec(
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            raw_out, raw_err = await proc.communicate()
            stdout = raw_out.decode(errors="replace")
            stderr = raw_err.decode(errors="replace")
            log.debug("CMD %s -> rc=%d\nstdout: %s", args, proc.returncode, stdout.strip())
            return stdout, stderr, proc.returncode or 0
        else:
            proc = await asyncio.create_subprocess_exec(
                *args,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await proc.communicate()
            return "", "", proc.returncode or 0


# ---------------------------------------------------------------------------
# Status parser
# ---------------------------------------------------------------------------

def _parse_warp_status(output: str) -> dict[str, Any]:
    """
    Parse the text output of `warp-cli status`.

    Example output (Linux):
        Status update: Connected
        Success
        IP: 104.28.x.x
        ...

    Example output (Windows / newer CLI):
        Status         : Connected
        Tunnel IP      : 172.16.0.2
        Endpoint       : 162.159.x.x:2408
    """
    result: dict[str, Any] = {"connected": False, "ip": None, "endpoint": None}

    lower = output.lower()
    # Connection state
    if "connected" in lower and "disconnected" not in lower:
        result["connected"] = True

    for line in output.splitlines():
        line_stripped = line.strip()
        line_lower = line_stripped.lower()

        # IP address
        if line_lower.startswith("ip:") or "tunnel ip" in line_lower:
            parts = line_stripped.split(":", 1)
            if len(parts) == 2:
                result["ip"] = parts[1].strip()

        # Endpoint
        elif "endpoint" in line_lower:
            parts = line_stripped.split(":", 1)
            if len(parts) == 2:
                result["endpoint"] = parts[1].strip()

    return result
