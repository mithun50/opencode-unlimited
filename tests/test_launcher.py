"""Tests for how ocu launches OpenCode."""

from __future__ import annotations

import pytest

from opencode_unlimited.launcher import build_proxy_env, with_private_server


@pytest.mark.parametrize(
    "args,expected",
    [
        ([], ["--standalone"]),
        (["--model", "x"], ["--standalone", "--model", "x"]),
        (["run", "hi"], ["run", "--standalone", "hi"]),
        (["run", "--standalone", "hi"], ["run", "--standalone", "hi"]),
        (["--server", "http://h:1"], ["--server", "http://h:1"]),
        (["--server=http://h:1"], ["--server=http://h:1"]),
        (["mcp", "list"], ["mcp", "list"]),
    ],
)
def test_with_private_server(args: list[str], expected: list[str]) -> None:
    """Regression: OpenCode's background service bypassed the proxy env."""
    assert with_private_server(args) == expected


def test_build_proxy_env_points_at_ocu() -> None:
    env = build_proxy_env(8877, base_env={"PATH": "x"})
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        assert env[key] == "http://127.0.0.1:8877"
    assert "127.0.0.1" in env["NO_PROXY"]
    assert env["PATH"] == "x"
