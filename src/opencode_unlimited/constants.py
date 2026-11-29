"""
constants.py - All package-wide constants for opencode-unlimited.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# Network / proxy ports
# ---------------------------------------------------------------------------

DEFAULT_PROXY_PORT: int = 8877
"""Local HTTP/HTTPS proxy port that ocu listens on."""

TOR_SOCKS_PORT: int = 9050
"""SOCKS5 port exposed by the local Tor daemon."""

TOR_CONTROL_PORT: int = 9051
"""Control port used to send NEWNYM signals to Tor."""

WARP_SOCKS_PORT: int = 40000
"""SOCKS5 port exposed by the Cloudflare WARP daemon (warp-svc)."""

DEFAULT_DASHBOARD_PORT: int = 7979
"""Port for the ocu HTTP status / metrics endpoint."""

# ---------------------------------------------------------------------------
# HTTP status codes
# ---------------------------------------------------------------------------

RATE_LIMIT_STATUS_CODE: int = 429
"""HTTP status code that triggers an automatic lane rotation."""

# ---------------------------------------------------------------------------
# Platform-aware config directory
# ---------------------------------------------------------------------------

def _resolve_config_dir() -> Path:
    """Return the platform-appropriate config directory for opencode-unlimited."""
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        # XDG Base Directory Specification
        xdg = os.environ.get("XDG_CONFIG_HOME", "")
        base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "opencode-unlimited"


CONFIG_DIR: Path = _resolve_config_dir()
"""Directory that stores all opencode-unlimited runtime files."""

CONFIG_FILE: Path = CONFIG_DIR / "config.toml"
"""Path to the TOML configuration file."""

PID_FILE: Path = CONFIG_DIR / "ocu.pid"
"""Path to the proxy daemon PID file."""

LOG_FILE: Path = CONFIG_DIR / "ocu.log"
"""Path to the rotating proxy log file."""

# ---------------------------------------------------------------------------
# API host
# ---------------------------------------------------------------------------

OPENCODE_API_HOST: str = "api.opencode.ai"
"""Upstream OpenCode API hostname (without scheme)."""

# ---------------------------------------------------------------------------
# Clean anycast / public DNS endpoints
# Used as the first lane when neither Tor nor WARP is preferred.
# These are well-known public anycast IPs that are globally reachable.
# ---------------------------------------------------------------------------

CLEAN_ENDPOINTS: list[str] = [
    "1.1.1.1",       # Cloudflare DNS anycast
    "1.0.0.1",       # Cloudflare DNS anycast (secondary)
    "8.8.8.8",       # Google Public DNS anycast
    "8.8.4.4",       # Google Public DNS anycast (secondary)
    "9.9.9.9",       # Quad9 anycast
    "149.112.112.112",  # Quad9 secondary anycast
    "208.67.222.222",   # OpenDNS anycast
    "208.67.220.220",   # OpenDNS secondary anycast
    "94.140.14.14",     # AdGuard DNS anycast
    "94.140.15.15",     # AdGuard DNS secondary anycast
    "185.228.168.9",    # CleanBrowsing anycast
    "76.76.2.0",        # Control D anycast
]
"""
A list of publicly routable anycast IP addresses used as egress IPs
for the clean-endpoint lane. The proxy randomly selects from this list
to distribute outbound connections across multiple network paths.
"""

# ---------------------------------------------------------------------------
# Misc
# ---------------------------------------------------------------------------

LOG_MAX_BYTES: int = 10 * 1024 * 1024   # 10 MB per log file
LOG_BACKUP_COUNT: int = 5               # keep 5 rotated log files

REQUEST_TIMEOUT_SECONDS: float = 30.0
"""Default timeout for upstream HTTP requests."""

LANE_COOLDOWN_SECONDS: float = 5.0
"""Minimum seconds to wait before re-trying a lane that returned 429."""

MAX_RETRIES_PER_LANE: int = 3
"""Maximum consecutive failures before marking a lane as degraded."""
