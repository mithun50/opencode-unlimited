"""Tests for lane naming, enable flags, and lane enable/disable in ProxyChain and OCUConfig."""

from __future__ import annotations

import pytest

from opencode_unlimited.config import OCUConfig
from opencode_unlimited.proxy.proxy_chain import Lane, ProxyChain


def test_default_config_priority_is_honoured() -> None:
    """Regression: default ["clean","warp","tor"] was rejected by ProxyChain, so WARP came first."""
    pc = ProxyChain(OCUConfig())
    assert pc.lanes[0] == Lane.CLEAN_ENDPOINT
    assert pc.lanes[:3] == [Lane.CLEAN_ENDPOINT, Lane.WARP, Lane.TOR]


@pytest.mark.parametrize("name", ["direct", "clean", "clean_endpoint", "warp", "tor"])
def test_config_accepts_every_lane_name(name: str) -> None:
    cfg = OCUConfig()
    cfg.lanes_priority = [name]
    assert cfg.lanes_priority == [name]


def test_config_rejects_unknown_lane() -> None:
    with pytest.raises(ValueError):
        OCUConfig(lanes_priority=["bogus"])


def test_disabled_lanes_are_not_in_rotation() -> None:
    cfg = OCUConfig(enable_tor=False, enable_warp=False)
    pc = ProxyChain(cfg)
    assert Lane.TOR not in pc.lanes
    assert Lane.WARP not in pc.lanes
    assert Lane.DIRECT in pc.lanes


def test_clean_endpoint_lane_is_direct() -> None:
    """Regression: it pointed SOCKS at 1.1.1.1:40000, which is not a SOCKS server."""
    assert ProxyChain(OCUConfig()).get_socks_url(Lane.CLEAN_ENDPOINT) is None


def test_disable_lane_keeps_current_and_never_empties() -> None:
    pc = ProxyChain(OCUConfig(lanes_priority=["tor", "direct"]))
    assert pc.current_lane == Lane.TOR
    pc.disable_lane(Lane.TOR)
    assert Lane.TOR not in pc.lanes
    assert pc.current_lane in pc.lanes
    pc.mark_failed(Lane.TOR)  # must not raise for a disabled lane
    pc.disable_lane(Lane.DIRECT)  # DIRECT can't be removed
    assert Lane.DIRECT in pc.lanes


def test_mark_success_resets_failures() -> None:
    pc = ProxyChain(OCUConfig())
    for _ in range(4):
        pc.mark_failed(Lane.WARP)
    assert pc._statuses[Lane.WARP].healthy is False
    pc.mark_success(Lane.WARP)
    assert pc._statuses[Lane.WARP].healthy is True
    assert pc._statuses[Lane.WARP].fail_count == 0
