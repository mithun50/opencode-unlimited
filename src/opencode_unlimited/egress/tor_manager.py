"""
tor_manager.py - Tor daemon manager for opencode-unlimited.

Starts/stops a Tor subprocess and rotates circuits via stem.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from pathlib import Path
from typing import Optional

from rich.console import Console

from ..constants import CONFIG_DIR
from .tor_installer import find_tor_binary

# No logging.basicConfig here: configuring the root logger at import time
# overrode the CLI's file logging. The application configures logging.
log = logging.getLogger(__name__)
console = Console()

TOR_DATA_DIR: Path = CONFIG_DIR / "tor-data"
"""Persistent Tor DataDirectory. Keeping the cached consensus makes restarts bootstrap faster."""

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Seconds to wait after NEWNYM before circuits are rebuilt
_NEWNYM_PAUSE: float = 5.0

# Bootstrap fails if no new "Bootstrapped N%" progress appears for this long.
# A cold start (empty DataDirectory) can take well over a minute on slow
# networks, so this is a stall timeout rather than a total timeout.
_BOOTSTRAP_TIMEOUT: float = 90.0
# Hard cap on total bootstrap time.
_BOOTSTRAP_MAX: float = 300.0
_BOOTSTRAP_RE = re.compile(r"Bootstrapped (\d+)%")
_BOOTSTRAP_POLL: float = 2.0

# Tor check URL (fetched through the SOCKS proxy)
_IP_CHECK_URL = "https://check.torproject.org/api/ip"


# ---------------------------------------------------------------------------
# TorManager
# ---------------------------------------------------------------------------

class TorManager:
    """
    Manages a Tor daemon subprocess, exposing a SOCKS5 proxy locally.

    Usage::

        manager = TorManager(socks_port=9050, control_port=9051)
        await manager.start()
        url = manager.get_socks_url()   # socks5://127.0.0.1:9050
        await manager.new_identity()
        await manager.stop()
    """

    def __init__(
        self,
        socks_port: int = 9050,
        control_port: int = 9051,
        control_password: str = "",
        data_dir: Path = TOR_DATA_DIR,
    ) -> None:
        self.socks_port = socks_port
        self.control_port = control_port
        self.control_password = control_password

        self._binary: Optional[str] = find_tor_binary()
        self._process: Optional[asyncio.subprocess.Process] = None
        self._torrc_path: Optional[Path] = None
        self._data_dir: Path = data_dir
        self._drain_task: Optional[asyncio.Task] = None
        self.external = False  # True when reusing a Tor we didn't start

        log.debug(
            "TorManager init (socks=%d, control=%d, binary=%s)",
            socks_port, control_port, self._binary,
        )

    # ------------------------------------------------------------------
    # Public helpers
    # ------------------------------------------------------------------

    @property
    def binary(self) -> Optional[str]:
        return self._binary

    def is_tor_available(self) -> bool:
        """Return True if a tor binary was found (PATH, ocu's bundle, or Tor Browser)."""
        if self._binary is None:
            self._binary = find_tor_binary()
        log.debug("tor binary: %s", self._binary)
        return self._binary is not None

    async def _socks_is_listening(self) -> bool:
        """True if something on socks_port answers a SOCKS5 greeting."""
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection("127.0.0.1", self.socks_port), 2.0
            )
        except (OSError, asyncio.TimeoutError):
            return False
        try:
            writer.write(b"\x05\x01\x00")
            await writer.drain()
            reply = await asyncio.wait_for(reader.readexactly(2), 2.0)
            return reply == b"\x05\x00"
        except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError):
            return False
        finally:
            writer.close()

    def get_socks_url(self) -> str:
        """Return the local SOCKS5 URL for this Tor instance."""
        return f"socks5://127.0.0.1:{self.socks_port}"

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> bool:
        """
        Start a Tor subprocess with a temporary torrc.

        Writes a minimal torrc to a temp directory, launches `tor -f <torrc>`,
        and waits for the bootstrap-complete log line.

        If a SOCKS5 server already answers on ``socks_port`` (a system Tor
        service or Tor Browser), it is reused instead of starting a second
        Tor that would fail to bind the port.

        Returns True when Tor is bootstrapped and ready.
        """
        if self._process is not None and self._process.returncode is None:
            log.warning("Tor already running (pid=%d)", self._process.pid)
            return True

        if await self._socks_is_listening():
            log.info("Reusing existing SOCKS5 proxy on 127.0.0.1:%d", self.socks_port)
            self.external = True
            return True

        if not self.is_tor_available():
            log.error("Tor binary not found. Install it with `ocu tor install`.")
            return False

        self._data_dir.mkdir(parents=True, exist_ok=True)
        self._torrc_path = self._data_dir / "torrc"
        torrc_content = _build_torrc(
            data_dir=self._data_dir,
            socks_port=self.socks_port,
            control_port=self.control_port,
            geoip_dir=_geoip_dir(Path(self._binary)),  # type: ignore[arg-type]
        )
        self._torrc_path.write_text(torrc_content, encoding="utf-8")
        log.debug("torrc written to %s:\n%s", self._torrc_path, torrc_content)

        log.info("Starting Tor: %s", self._binary)
        self._process = await asyncio.create_subprocess_exec(
            self._binary,  # type: ignore[arg-type]
            "-f", str(self._torrc_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )

        bootstrapped = await self._wait_for_bootstrap()
        if bootstrapped:
            # Keep reading Tor's stdout. If nobody drains the pipe, Tor
            # blocks on its next log write once the OS buffer fills.
            self._drain_task = asyncio.create_task(self._drain_stdout())
            log.info(
                "Tor ready on %s, control :%d (pid=%d)",
                self.get_socks_url(), self.control_port, self._process.pid,
            )
        else:
            log.error("Tor bootstrap failed or timed out; stopping it.")
            await self.stop()
        return bootstrapped

    async def _drain_stdout(self) -> None:
        proc = self._process
        if proc is None or proc.stdout is None:
            return
        try:
            while line := await proc.stdout.readline():
                log.debug("[tor] %s", line.decode(errors="replace").rstrip())
        except (asyncio.CancelledError, OSError):
            pass

    async def stop(self) -> None:
        """Kill the Tor subprocess we started (an external Tor is left alone)."""
        if self._drain_task is not None:
            self._drain_task.cancel()
            self._drain_task = None
        if self._process is not None:
            try:
                self._process.kill()
                await self._process.wait()
                log.info("Process terminated")
            except ProcessLookupError:
                pass
            finally:
                self._process = None

    # ------------------------------------------------------------------
    # Circuit management
    # ------------------------------------------------------------------

    async def new_identity(self) -> bool:
        """
        Send SIGNAL NEWNYM to the Tor control port and wait for the
        new circuit to be established.

        Uses stem.control.Controller in a thread executor because stem
        is synchronous.

        Returns True on success.
        """
        try:
            loop = asyncio.get_event_loop()
            await loop.run_in_executor(None, self._sync_new_identity)
            # Give Tor time to build fresh circuits
            log.info("Waiting %.0fs for new circuits...", _NEWNYM_PAUSE)
            await asyncio.sleep(_NEWNYM_PAUSE)
            log.info("New identity ready")
            return True
        except Exception as exc:  # noqa: BLE001
            log.error("new_identity failed: %s", exc)
            return False

    def _sync_new_identity(self) -> None:
        """Synchronous stem call -- run in executor to avoid blocking the loop."""
        try:
            from stem.control import Controller  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError("stem library not installed: pip install stem") from exc

        with Controller.from_port(port=self.control_port) as ctrl:
            if self.control_password:
                ctrl.authenticate(password=self.control_password)
            else:
                ctrl.authenticate()
            ctrl.signal("NEWNYM")
            log.debug("SIGNAL NEWNYM sent via stem")

    # ------------------------------------------------------------------
    # IP query
    # ------------------------------------------------------------------

    async def get_current_exit_ip(self) -> Optional[str]:
        """
        Return the current Tor exit IP, or None on failure.

        Attempts to fetch a JSON IP-check endpoint through the Tor
        SOCKS proxy using httpx.
        """
        try:
            import httpx  # type: ignore[import-untyped]
        except ImportError:
            log.error("httpx not installed: pip install httpx[socks]")
            return None

        proxy_url = self.get_socks_url()
        try:
            async with httpx.AsyncClient(proxy=proxy_url, timeout=20) as client:
                resp = await client.get(_IP_CHECK_URL)
                resp.raise_for_status()
                data = resp.json()
                ip: str = data.get("IP") or data.get("ip") or str(data)
                log.info("Exit IP: %s", ip)
                return ip
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not determine Tor exit IP: %s", exc)
            return None

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    async def _wait_for_bootstrap(self) -> bool:
        """
        Read Tor's stdout until it reports 100% bootstrap or timeout.
        Returns True when bootstrap completes.
        """
        if self._process is None or self._process.stdout is None:
            return False

        start = time.monotonic()
        deadline = start + _BOOTSTRAP_TIMEOUT
        best = -1
        while time.monotonic() < min(deadline, start + _BOOTSTRAP_MAX):
            try:
                line_bytes = await asyncio.wait_for(
                    self._process.stdout.readline(), timeout=_BOOTSTRAP_POLL
                )
            except asyncio.TimeoutError:
                # Tor may still be starting; check if process died
                if self._process.returncode is not None:
                    log.error("Tor process exited unexpectedly (rc=%d)", self._process.returncode)
                    return False
                continue

            if not line_bytes:
                # EOF -- process ended
                return False

            line = line_bytes.decode(errors="replace").strip()
            log.debug("[Tor stdout] %s", line)

            m = _BOOTSTRAP_RE.search(line)
            if m:
                pct = int(m.group(1))
                if pct >= 100:
                    return True
                if pct > best:
                    best = pct
                    deadline = time.monotonic() + _BOOTSTRAP_TIMEOUT

        return False


# ---------------------------------------------------------------------------
# torrc builder
# ---------------------------------------------------------------------------

def _torrc_path_value(path: Path) -> str:
    r"""
    Quote a path for torrc. Paths with spaces (e.g. ``C:\Users\Jane Doe``)
    must be quoted, and inside quotes torrc treats backslash as an escape,
    so backslashes are doubled.
    """
    escaped = str(path).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _geoip_dir(binary: Path) -> Optional[Path]:
    """The expert bundle ships ``data/geoip*`` next to ``tor/``."""
    data = binary.parent.parent / "data"
    return data if (data / "geoip").is_file() else None


def _build_torrc(
    data_dir: Path,
    socks_port: int,
    control_port: int,
    geoip_dir: Optional[Path] = None,
) -> str:
    """Generate a minimal torrc for the managed Tor process."""
    lines = [
        f"DataDirectory {_torrc_path_value(data_dir)}",
        f"SocksPort 127.0.0.1:{socks_port}",
        f"ControlPort 127.0.0.1:{control_port}",
        "CookieAuthentication 1",
        "Log notice stdout",
        # Tor exits by itself when this process dies (crash, TerminateProcess).
        f"__OwningControllerProcess {os.getpid()}",
    ]
    if geoip_dir is not None:
        lines.append(f"GeoIPFile {_torrc_path_value(geoip_dir / 'geoip')}")
        if (geoip_dir / "geoip6").is_file():
            lines.append(f"GeoIPv6File {_torrc_path_value(geoip_dir / 'geoip6')}")
    return "\n".join(lines) + "\n"
