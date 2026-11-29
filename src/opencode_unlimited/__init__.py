"""
opencode-unlimited
==================
A smart proxy-rotation layer for the OpenCode API that absorbs 429
rate-limit responses by cycling through Tor, Cloudflare WARP, and
clean anycast endpoints.

CLI entry point: ``ocu``
"""

__version__ = "0.1.0"
__all__ = ["__version__"]
