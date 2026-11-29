"""
proxy_chain.py - Egress lane manager for opencode-unlimited.

Manages a prioritized list of egress lanes (DIRECT, WARP, TOR, CLEAN_ENDPOINT),
tracks health state per lane, rotates on failures, and exposes a rich status
table.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import List, Optional

import httpx
from rich.table import Table
from rich.text import Text

from ..constants import (
    OPENCODE_API_HOST,
    RATE_LIMIT_STATUS_CODE,
    TOR_SOCKS_PORT,
    WARP_SOCKS_PORT,
)

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Enums & dataclasses
# ---------------------------------------------------------------------------


class Lane(str, Enum):
    """Available egress lanes, in rough trust/privacy order."""

    DIRECT = "direct"
    WARP = "warp"
    TOR = "tor"
    CLEAN_ENDPOINT = "clean_endpoint"


@dataclass
class LaneStatus:
    """Runtime health record for a single lane."""

    lane: Lane
    healthy: bool = True
    last_checked: datetime = field(
        default_factory=lambda: datetime.now(tz=timezone.utc)
    )
    fail_count: int = 0

    def reset(self) -> None:
        """Mark lane healthy again and clear the fail counter."""
        self.healthy = True
        self.fail_count = 0
        self.last_checked = datetime.now(tz=timezone.utc)
        log.debug("Lane %s reset to healthy.", self.lane.value)


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

FAIL_THRESHOLD = 3          # lane goes unhealthy once fail_count exceeds this
HEALTH_CHECK_TIMEOUT = 10.0  # seconds

# Config-file spellings accepted for each lane. "clean" is the name used in
# the default config and README; it maps to the clean-endpoint lane.
LANE_ALIASES: dict[str, Lane] = {
    "direct": Lane.DIRECT,
    "warp": Lane.WARP,
    "tor": Lane.TOR,
    "clean": Lane.CLEAN_ENDPOINT,
    "clean_endpoint": Lane.CLEAN_ENDPOINT,
}

# Config flag that switches each optional lane off. DIRECT is always available
# so the proxy can never end up with an empty rotation.
_ENABLE_FLAGS: dict[Lane, str] = {
    Lane.WARP: "enable_warp",
    Lane.TOR: "enable_tor",
    Lane.CLEAN_ENDPOINT: "enable_clean_endpoints",
}


# ---------------------------------------------------------------------------
# ProxyChain
# ---------------------------------------------------------------------------


class ProxyChain:
    """
    Maintains an ordered list of egress lanes and rotates through them as
    failures are detected.

    Priority is taken from ``config.lanes_priority`` (a list of lane name
    strings).  Lanes not present in the config are appended in default order
    at the end.
    """

    def __init__(self, config) -> None:
        self._config = config
        lanes = self._build_priority(getattr(config, "lanes_priority", []))
        self._lanes: List[Lane] = [
            lane
            for lane in lanes
            if lane not in _ENABLE_FLAGS or getattr(config, _ENABLE_FLAGS[lane], True) is not False
        ]
        self._health_check_url = (
            f"https://{getattr(config, 'opencode_api_host', None) or OPENCODE_API_HOST}/"
        )
        self._statuses: dict[Lane, LaneStatus] = {
            lane: LaneStatus(lane=lane) for lane in self._lanes
        }
        self._index: int = 0  # index into self._lanes
        log.info(
            "ProxyChain initialised. Priority: %s",
            [l.value for l in self._lanes],
        )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _build_priority(priority_names: List[str]) -> List[Lane]:
        """
        Build an ordered lane list respecting user-configured priority.
        Unknown names are silently skipped; missing lanes are appended.
        """
        seen: set[Lane] = set()
        result: List[Lane] = []

        for name in priority_names:
            lane = LANE_ALIASES.get(str(name).lower())
            if lane is None:
                log.warning("Unknown lane name in config: %r - skipping.", name)
                continue
            if lane not in seen:
                result.append(lane)
                seen.add(lane)

        # Append any lanes not covered by the config in default order
        for lane in Lane:
            if lane not in seen:
                result.append(lane)

        return result

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def current_lane(self) -> Lane:
        """Return the lane currently at the head of the rotation."""
        return self._lanes[self._index]

    @property
    def current_status(self) -> LaneStatus:
        return self._statuses[self.current_lane]

    @property
    def lanes(self) -> List[Lane]:
        """Lanes in rotation order (copy)."""
        return list(self._lanes)

    def disable_lane(self, lane: Lane) -> None:
        """
        Remove *lane* from rotation, e.g. because Tor or WARP failed to start.
        DIRECT can't be removed, so there is always at least one lane.
        """
        if lane == Lane.DIRECT or lane not in self._lanes:
            return
        current = self.current_lane
        self._lanes.remove(lane)
        self._statuses.pop(lane, None)
        if Lane.DIRECT not in self._lanes:
            self._lanes.append(Lane.DIRECT)
            self._statuses[Lane.DIRECT] = LaneStatus(lane=Lane.DIRECT)
        self._index = self._lanes.index(current) if current in self._lanes else 0
        log.info("Lane %s disabled; rotation is now %s.", lane.value, [l.value for l in self._lanes])

    def mark_success(self, lane: Lane) -> None:
        """Clear the fail counter after a successful request, so failures must be consecutive."""
        status = self._statuses.get(lane)
        if status is not None and (status.fail_count or not status.healthy):
            status.reset()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def rotate(self) -> Lane:
        """
        Move to the next healthy lane in the priority list.

        If all lanes are unhealthy, reset all and start over from the
        beginning (best-effort recovery).
        """
        original_index = self._index

        for _ in range(len(self._lanes)):
            self._index = (self._index + 1) % len(self._lanes)
            candidate = self._lanes[self._index]
            if self._statuses[candidate].healthy:
                log.info(
                    "Rotated from %s to %s.",
                    self._lanes[original_index].value,
                    candidate.value,
                )
                return candidate

        # All lanes exhausted - reset and fall back to index 0
        log.warning("All lanes unhealthy; resetting all statuses and restarting.")
        for status in self._statuses.values():
            status.reset()
        self._index = 0
        return self._lanes[0]

    def mark_failed(self, lane: Lane) -> None:
        """
        Increment the fail counter for *lane*.  If the counter exceeds
        ``FAIL_THRESHOLD``, mark the lane unhealthy.
        """
        status = self._statuses.get(lane)
        if status is None:  # lane was disabled meanwhile
            return
        status.fail_count += 1
        status.last_checked = datetime.now(tz=timezone.utc)
        log.debug(
            "Lane %s fail_count -> %d (threshold %d).",
            lane.value,
            status.fail_count,
            FAIL_THRESHOLD,
        )
        if status.fail_count > FAIL_THRESHOLD:
            status.healthy = False
            log.warning(
                "Lane %s marked UNHEALTHY after %d failures.",
                lane.value,
                status.fail_count,
            )

    def get_socks_url(self, lane: Optional[Lane] = None) -> Optional[str]:
        """
        Return the SOCKS5 proxy URL for the given lane (defaults to
        ``current_lane``).  Returns ``None`` for ``DIRECT``.
        """
        target = lane if lane is not None else self.current_lane

        if target == Lane.DIRECT:
            return None
        if target == Lane.WARP:
            return f"socks5://127.0.0.1:{WARP_SOCKS_PORT}"
        if target == Lane.TOR:
            return f"socks5://127.0.0.1:{TOR_SOCKS_PORT}"
        if target == Lane.CLEAN_ENDPOINT:
            # The clean-endpoint lane is a direct connection. The previous
            # implementation built socks5://1.1.1.1:40000, but public DNS
            # anycast IPs are not SOCKS servers, so that lane always failed.
            return None

        return None  # pragma: no cover

    async def health_check_all(self) -> None:
        """
        Concurrently ping ``HEALTH_CHECK_URL`` through every lane and update
        health status accordingly.
        """
        log.info("Starting health check on all %d lanes.", len(self._lanes))
        tasks = [self._check_lane(lane) for lane in self._lanes]
        await asyncio.gather(*tasks, return_exceptions=True)
        log.info("Health check complete.")

    async def _check_lane(self, lane: Lane) -> None:
        status = self._statuses[lane]
        proxy_url = self.get_socks_url(lane)

        try:
            async with httpx.AsyncClient(
                proxy=proxy_url,
                timeout=HEALTH_CHECK_TIMEOUT,
                trust_env=False,
            ) as client:
                # Any HTTP answer from the real upstream proves the lane can
                # reach it. 4xx (e.g. 401/404 on "/") still counts as reachable.
                resp = await client.get(self._health_check_url)
                if resp.status_code == RATE_LIMIT_STATUS_CODE:
                    log.warning("Health check: lane %s got 429.", lane.value)
                    status.healthy = True  # reachable, just rate-limited
                elif resp.status_code < 500:
                    status.healthy = True
                    status.fail_count = 0
                    log.debug("Lane %s healthy (HTTP %d).", lane.value, resp.status_code)
                else:
                    raise httpx.HTTPStatusError(
                        f"HTTP {resp.status_code}", request=resp.request, response=resp
                    )
        except Exception as exc:
            status.fail_count += 1
            status.healthy = False
            log.warning("Lane %s health-check failed: %s", lane.value, exc)
        finally:
            status.last_checked = datetime.now(tz=timezone.utc)

    def status_table(self) -> Table:
        """Return a :class:`rich.table.Table` summarising all lane statuses."""
        table = Table(
            title="Egress Lane Health",
            show_header=True,
            header_style="bold magenta",
        )
        table.add_column("Lane", style="cyan", no_wrap=True)
        table.add_column("Status", justify="center")
        table.add_column("Fails", justify="right")
        table.add_column("Last Checked", style="dim")
        table.add_column("SOCKS URL")

        active = self.current_lane

        for lane in self._lanes:
            st = self._statuses[lane]
            marker = " [bold yellow]*[/bold yellow]" if lane == active else ""
            name_cell = Text.from_markup(f"{lane.value}{marker}")
            health_cell = (
                Text.from_markup("[bold green]OK[/bold green]")
                if st.healthy
                else Text.from_markup("[bold red]DOWN[/bold red]")
            )
            socks = self.get_socks_url(lane) or "[dim]none[/dim]"
            table.add_row(
                name_cell,
                health_cell,
                str(st.fail_count),
                st.last_checked.strftime("%H:%M:%S UTC"),
                socks,
            )

        return table
