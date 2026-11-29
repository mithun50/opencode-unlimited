"""
zen_guard.py - Rate-limit watcher for opencode-unlimited.

Monitors 429 responses, triggers proxy lane rotation, records events,
and surfaces status via rich panels.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Awaitable, List, Optional

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

logger = logging.getLogger(__name__)
console = Console(stderr=True)

# Maximum number of rate-limit events to keep in memory.
_MAX_EVENTS = 200

# Regex that matches log lines emitted by aiohttp / httpx when a 429 is seen.
_PATTERN_429 = re.compile(
    r"(?P<url>https?://\S+).*?429|429.*?(?P<url2>https?://\S+)",
    re.IGNORECASE,
)
_RETRY_AFTER_PATTERN = re.compile(r"retry[_-]?after[:\s=]+(?P<sec>\d+)", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass
class RateLimitEvent:
    """Represents a single 429 rate-limit detection."""

    timestamp: datetime
    lane: str
    url: str
    retry_after: Optional[int] = None

    def __str__(self) -> str:  # noqa: D105
        ra = f"  retry_after={self.retry_after}s" if self.retry_after is not None else ""
        return (
            f"[{self.timestamp.strftime('%H:%M:%S')}] "
            f"lane={self.lane}  url={self.url}{ra}"
        )


# ---------------------------------------------------------------------------
# ZenGuard
# ---------------------------------------------------------------------------


class ZenGuard:
    """
    Watches for HTTP 429 rate-limit conditions, rotates the proxy lane,
    optionally triggers an auto-resume handler, and keeps a rolling log
    of events for status reporting.
    """

    def __init__(
        self,
        proxy_chain,
        auto_resume_handler: Optional[Callable[[], Awaitable[None]]] = None,
    ) -> None:
        """
        Parameters
        ----------
        proxy_chain:
            An instance of ``ProxyChain``; used to call ``rotate()``.
        auto_resume_handler:
            Optional async callable invoked after every 429 detection.
            Typically ``AutoResume.resume``.
        """
        self._proxy_chain = proxy_chain
        self._auto_resume_handler = auto_resume_handler
        self._events: List[RateLimitEvent] = []
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # Core handler
    # ------------------------------------------------------------------

    async def on_rate_limit(
        self,
        url: str,
        lane: str,
        retry_after: Optional[int] = None,
        rotate: bool = True,
    ) -> None:
        """
        Called by the proxy when a 429 response is detected.

        1. Logs a rich warning panel.
        2. Rotates the proxy lane (skipped when ``rotate=False``, used when
           the caller such as ZenProxy already owns rotation).
        3. Invokes auto_resume_handler when configured.
        4. Records the event.
        """
        event = RateLimitEvent(
            timestamp=datetime.now(tz=timezone.utc),
            lane=lane,
            url=url,
            retry_after=retry_after,
        )

        # Rich warning panel
        body_lines: List[str] = [
            f"[bold yellow]URL:[/]        {url}",
            f"[bold yellow]Lane:[/]       {lane}",
        ]
        if retry_after is not None:
            body_lines.append(f"[bold yellow]Retry-After:[/] {retry_after}s")
        body_lines.append(f"[bold yellow]Time:[/]       {event.timestamp.isoformat()}")

        panel = Panel(
            "\n".join(body_lines),
            title="[bold red]429 Rate Limit Detected[/]",
            border_style="red",
            expand=False,
        )
        console.print(panel)
        logger.warning(
            "429 rate-limit on lane=%s url=%s retry_after=%s",
            lane,
            url,
            retry_after,
        )

        # Rotate lane
        if rotate:
            try:
                self._proxy_chain.rotate()
                logger.info("Proxy lane rotated to: %s", self._proxy_chain.current_lane)
            except Exception as exc:  # noqa: BLE001
                logger.error("Lane rotation failed: %s", exc)

        # Auto-resume handler
        if self._auto_resume_handler is not None:
            try:
                await self._auto_resume_handler()
            except Exception as exc:  # noqa: BLE001
                logger.error("auto_resume_handler raised: %s", exc)

        # Record event (thread-safe under asyncio lock)
        async with self._lock:
            self._events.append(event)
            if len(self._events) > _MAX_EVENTS:
                self._events = self._events[-_MAX_EVENTS:]

    # ------------------------------------------------------------------
    # Event accessors
    # ------------------------------------------------------------------

    def get_events(self) -> List[RateLimitEvent]:
        """Return a snapshot of recent :class:`RateLimitEvent` objects."""
        return list(self._events)

    def clear_events(self) -> None:
        """Discard all recorded rate-limit events."""
        self._events.clear()

    # ------------------------------------------------------------------
    # Log-file watcher
    # ------------------------------------------------------------------

    async def watch_log_file(self, log_path: str | Path, poll_interval: float = 1.0) -> None:
        """
        Tail *log_path* indefinitely, calling :meth:`on_rate_limit` whenever
        a line matching a 429 pattern is found.

        Parameters
        ----------
        log_path:
            Absolute or relative path to the log file to tail.
        poll_interval:
            Seconds to sleep between read attempts when no new data is available.
        """
        log_path = Path(log_path)
        logger.info("ZenGuard watching log file: %s", log_path)

        # Wait for the file to exist
        while not log_path.exists():
            logger.debug("Log file not yet present, waiting: %s", log_path)
            await asyncio.sleep(poll_interval)

        try:
            current_lane = str(self._proxy_chain.current_lane)
        except Exception:  # noqa: BLE001
            current_lane = "UNKNOWN"

        with log_path.open("r", encoding="utf-8", errors="replace") as fh:
            # Seek to end so we only process new lines.
            fh.seek(0, 2)
            while True:
                line = fh.readline()
                if not line:
                    await asyncio.sleep(poll_interval)
                    continue

                # Update lane snapshot from live proxy_chain.
                try:
                    current_lane = str(self._proxy_chain.current_lane)
                except Exception:  # noqa: BLE001
                    pass

                m = _PATTERN_429.search(line)
                if m:
                    url = m.group("url") or m.group("url2") or "unknown"
                    retry_after: Optional[int] = None
                    rm = _RETRY_AFTER_PATTERN.search(line)
                    if rm:
                        retry_after = int(rm.group("sec"))
                    await self.on_rate_limit(url=url, lane=current_lane, retry_after=retry_after)

    # ------------------------------------------------------------------
    # Status panel
    # ------------------------------------------------------------------

    def status_panel(self, n: int = 10) -> Panel:
        """
        Build and return a :class:`rich.panel.Panel` showing the last *n*
        rate-limit events.

        Parameters
        ----------
        n:
            Maximum number of events to display (most recent first).
        """
        events = self._events[-n:][::-1]  # most recent first

        table = Table(
            "Time (UTC)",
            "Lane",
            "URL",
            "Retry-After",
            show_header=True,
            header_style="bold cyan",
            expand=True,
        )

        if not events:
            table.add_row("[dim]No events recorded[/]", "", "", "")
        else:
            for ev in events:
                ra_str = f"{ev.retry_after}s" if ev.retry_after is not None else "-"
                table.add_row(
                    ev.timestamp.strftime("%H:%M:%S"),
                    ev.lane,
                    Text(ev.url, overflow="fold"),
                    ra_str,
                )

        return Panel(
            table,
            title=f"[bold green]ZenGuard - Rate Limit Events (last {n})[/]",
            border_style="green",
            expand=False,
        )
