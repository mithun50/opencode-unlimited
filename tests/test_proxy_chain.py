"""
Unit tests for ProxyChain.

Run with:  pytest tests/test_proxy_chain.py -v
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from opencode_unlimited.proxy.proxy_chain import Lane, LaneStatus, ProxyChain


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_config(priority: list[str] | None = None) -> MagicMock:
    """Return a minimal mock config object."""
    cfg = MagicMock()
    cfg.lanes_priority = priority or []
    return cfg


# ---------------------------------------------------------------------------
# Test: ProxyChain initialisation
# ---------------------------------------------------------------------------


class TestProxyChainInit:
    def test_default_priority_covers_all_lanes(self) -> None:
        """When no priority is configured, all lanes are present."""
        pc = ProxyChain(_make_config())
        lane_set = {ls for ls in pc._lanes}
        assert set(Lane) == lane_set

    def test_custom_priority_respected(self) -> None:
        """User-defined lane order is honoured at the front of the list."""
        pc = ProxyChain(_make_config(["tor", "warp", "direct"]))
        assert pc._lanes[0] == Lane.TOR
        assert pc._lanes[1] == Lane.WARP
        assert pc._lanes[2] == Lane.DIRECT

    def test_initial_current_lane_is_first(self) -> None:
        """The current lane starts at index 0."""
        pc = ProxyChain(_make_config(["warp", "tor"]))
        assert pc.current_lane == Lane.WARP


# ---------------------------------------------------------------------------
# Test: rotate()
# ---------------------------------------------------------------------------


class TestRotate:
    def test_rotate_advances_to_next_healthy_lane(self) -> None:
        pc = ProxyChain(_make_config(["direct", "warp", "tor"]))
        first = pc.current_lane
        new_lane = pc.rotate()
        assert new_lane != first
        assert new_lane == pc.current_lane

    def test_rotate_skips_unhealthy_lanes(self) -> None:
        pc = ProxyChain(_make_config(["direct", "warp", "tor", "clean_endpoint"]))
        # Mark WARP as unhealthy
        pc._statuses[Lane.WARP].healthy = False
        # Starting from DIRECT, next healthy should be TOR (skipping WARP)
        new_lane = pc.rotate()
        assert new_lane == Lane.TOR

    def test_rotate_resets_all_when_all_unhealthy(self) -> None:
        """If every lane is degraded, rotate() resets all and returns lane 0."""
        pc = ProxyChain(_make_config())
        for status in pc._statuses.values():
            status.healthy = False
        result = pc.rotate()
        assert result == pc._lanes[0]
        # All statuses should be reset to healthy
        assert all(s.healthy for s in pc._statuses.values())


# ---------------------------------------------------------------------------
# Test: mark_failed()
# ---------------------------------------------------------------------------


class TestMarkFailed:
    def test_fail_count_increments(self) -> None:
        pc = ProxyChain(_make_config())
        pc.mark_failed(Lane.DIRECT)
        assert pc._statuses[Lane.DIRECT].fail_count == 1

    def test_lane_marked_unhealthy_after_threshold(self) -> None:
        pc = ProxyChain(_make_config())
        # FAIL_THRESHOLD is 3, so 4 failures should mark it unhealthy
        for _ in range(4):
            pc.mark_failed(Lane.DIRECT)
        assert pc._statuses[Lane.DIRECT].healthy is False


# ---------------------------------------------------------------------------
# Test: get_socks_url()
# ---------------------------------------------------------------------------


class TestGetSocksUrl:
    def test_direct_returns_none(self) -> None:
        pc = ProxyChain(_make_config())
        assert pc.get_socks_url(Lane.DIRECT) is None

    def test_warp_returns_socks5_url(self) -> None:
        pc = ProxyChain(_make_config())
        url = pc.get_socks_url(Lane.WARP)
        assert url is not None
        assert url.startswith("socks5://")

    def test_tor_returns_socks5_url(self) -> None:
        pc = ProxyChain(_make_config())
        url = pc.get_socks_url(Lane.TOR)
        assert url is not None
        assert "9050" in url

    def test_defaults_to_current_lane(self) -> None:
        pc = ProxyChain(_make_config(["direct"]))
        assert pc.get_socks_url() is None


# ---------------------------------------------------------------------------
# Test: status_table()
# ---------------------------------------------------------------------------


class TestStatusTable:
    def test_status_table_has_all_lanes(self) -> None:
        from rich.table import Table
        pc = ProxyChain(_make_config())
        table = pc.status_table()
        assert isinstance(table, Table)
        assert table.row_count == len(Lane)
