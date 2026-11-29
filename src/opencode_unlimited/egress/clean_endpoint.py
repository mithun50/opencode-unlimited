"""
clean_endpoint.py - Clean endpoint benchmarker for opencode-unlimited.

Discovers the lowest-latency reachable endpoint from a list of candidates,
suitable for use as a direct egress lane when WARP and Tor are unavailable.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Optional

import httpx
from rich.console import Console
from rich.table import Table

log = logging.getLogger(__name__)
console = Console()

# ---------------------------------------------------------------------------
# Default ping URL template -- we HEAD the endpoint directly
# ---------------------------------------------------------------------------
_PING_PATH = "/"
_PING_TIMEOUT = 5.0  # seconds per probe


# ---------------------------------------------------------------------------
# Dataclass
# ---------------------------------------------------------------------------

@dataclass
class EndpointBenchmark:
    """Result of a single endpoint latency probe."""

    host: str
    latency_ms: float = float("inf")
    reachable: bool = False


# ---------------------------------------------------------------------------
# CleanEndpointManager
# ---------------------------------------------------------------------------

class CleanEndpointManager:
    """
    Pings a list of HTTPS endpoints concurrently and tracks the best one
    (lowest latency, reachable).

    Usage::

        manager = CleanEndpointManager(endpoints=["1.1.1.1", "8.8.8.8"])
        await manager.ping_all()
        best = manager.best_endpoint()
        print(manager.status_table())
    """

    def __init__(self, endpoints: Optional[list[str]] = None) -> None:
        if endpoints is None:
            # Lazy import to avoid circular imports at module load time
            from opencode_unlimited.constants import CLEAN_ENDPOINTS  # type: ignore[import-not-found]
            endpoints = list(CLEAN_ENDPOINTS)

        if not endpoints:
            raise ValueError("endpoints list must not be empty")

        self._endpoints: list[str] = endpoints
        self._results: dict[str, EndpointBenchmark] = {
            ep: EndpointBenchmark(host=ep) for ep in endpoints
        }
        log.debug("CleanEndpointManager tracking %d endpoints", len(endpoints))

    # ------------------------------------------------------------------
    # Benchmarking
    # ------------------------------------------------------------------

    async def ping_all(self) -> list[EndpointBenchmark]:
        """
        Probe every endpoint concurrently via HTTPS HEAD request.
        Updates internal results and returns the list of benchmarks.
        """
        log.info("[bold cyan]CleanEndpoint[/] Pinging %d endpoints...", len(self._endpoints), extra={"markup": True})
        tasks = [self._probe(ep) for ep in self._endpoints]
        results: list[EndpointBenchmark] = await asyncio.gather(*tasks)
        reachable_count = sum(1 for r in results if r.reachable)
        log.info(
            "[bold green]CleanEndpoint[/] %d/%d reachable",
            reachable_count, len(results),
            extra={"markup": True},
        )
        return results

    async def _probe(self, host: str) -> EndpointBenchmark:
        """Probe a single host and update internal state."""
        benchmark = self._results[host]
        url = f"https://{host}{_PING_PATH}"
        try:
            async with httpx.AsyncClient(timeout=_PING_TIMEOUT, verify=False) as client:
                t0 = time.perf_counter()
                resp = await client.head(url, follow_redirects=True)
                latency_ms = (time.perf_counter() - t0) * 1000.0
                benchmark.latency_ms = latency_ms
                benchmark.reachable = resp.status_code < 500
                log.debug(
                    "  %s -> %dms (HTTP %d)",
                    host, int(latency_ms), resp.status_code,
                )
        except Exception as exc:  # noqa: BLE001
            benchmark.reachable = False
            benchmark.latency_ms = float("inf")
            log.debug("  %s -> UNREACHABLE (%s)", host, exc)
        return benchmark

    # ------------------------------------------------------------------
    # Selection
    # ------------------------------------------------------------------

    def best_endpoint(self) -> Optional[str]:
        """Return the hostname of the fastest reachable endpoint."""
        candidates = [b for b in self._results.values() if b.reachable]
        if not candidates:
            log.warning("[bold red]CleanEndpoint[/] No reachable endpoints found", extra={"markup": True})
            return None
        best = min(candidates, key=lambda b: b.latency_ms)
        log.info(
            "[bold green]CleanEndpoint[/] Best endpoint: %s (%.1fms)",
            best.host, best.latency_ms,
            extra={"markup": True},
        )
        return best.host

    def get_socks_url(self, endpoint: str) -> str:
        """
        Return a proxy URL for the given endpoint.

        For clean endpoints this is a direct HTTPS URL (no SOCKS tunnel);
        callers may use the endpoint as a Host override or direct target.
        """
        return f"https://{endpoint}"

    # ------------------------------------------------------------------
    # Display
    # ------------------------------------------------------------------

    def status_table(self) -> Table:
        """Return a rich Table showing all endpoints and their latency."""
        table = Table(title="Clean Endpoint Status", show_header=True, header_style="bold magenta")
        table.add_column("Host", style="cyan", no_wrap=True)
        table.add_column("Reachable", justify="center")
        table.add_column("Latency (ms)", justify="right")

        # Sort: reachable first, then by latency
        sorted_results = sorted(
            self._results.values(),
            key=lambda b: (not b.reachable, b.latency_ms),
        )

        for b in sorted_results:
            reachable_str = "[green]YES[/]" if b.reachable else "[red]NO[/]"
            if b.latency_ms == float("inf"):
                latency_str = "[dim]--[/]"
            else:
                latency_str = f"{b.latency_ms:.1f}"
            table.add_row(b.host, reachable_str, latency_str)

        return table

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def endpoints(self) -> list[str]:
        """The full list of monitored endpoints."""
        return list(self._endpoints)

    @property
    def results(self) -> list[EndpointBenchmark]:
        """Current benchmark results for all endpoints."""
        return list(self._results.values())
