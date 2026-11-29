# Changelog

All notable changes are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [2026.11.29]

### Changed

- Cleaned up lint warnings across the codebase: unused imports, deprecated typing imports (`Optional`/`List`/`Dict` to modern syntax), ambiguous single-letter variable names, and missing `from exc` on re-raised exceptions in the CLI's error handling.

## [0.1.0] - 2026-11-29

### Added

- `ocu tor status`, `ocu tor install`, `ocu tor path`, and `ocu tor renew`.
- Tor installer: the official Tor Expert Bundle on Windows (SHA-256 verified, extracted to `%LOCALAPPDATA%\opencode-unlimited\tor`), with an optional user-PATH update. Package managers on macOS, Linux, and Termux.
- `ocu start` / `ocu run` offer to install Tor when the Tor lane is on and Tor is missing.
- Reuse of an existing Tor already listening on `127.0.0.1:9050`.
- CONNECT failover: if a lane can't open the tunnel, the next lane is tried before returning 502.
- Streaming pass-through for plain-HTTP responses (server-sent events are no longer buffered).
- Network-flow test suite (real TLS, fake SOCKS5 lanes, simulated per-lane rate limits), plus docs, contributing guide, code of conduct, and security policy.

### Fixed

- HTTPS never worked: aiohttp could not route `CONNECT host:443`, so every tunnel got a 404. The proxy now runs on asyncio streams.
- Every plain-HTTP request crashed on httpx 0.28 (`proxies=` argument removed).
- The 429 handler called the guard without its required arguments, and one 429 rotated two lanes.
- The proxy followed redirects itself instead of passing 3xx responses to the client.
- The default `lanes_priority` (`clean`) was rejected by the lane manager, so WARP was used first.
- The clean-endpoint lane pointed SOCKS at public DNS IPs (`1.1.1.1:40000`) and always failed.
- Lanes that were disabled or whose service failed to start stayed in rotation.
- Unquoted torrc paths broke Tor on profiles with spaces (for example `C:\Users\Jane Doe`).
- Tor could stall because its stdout pipe was never drained after bootstrap.
- Cold Tor bootstraps over 90 seconds were killed. The timeout now resets on progress (5 minute cap).
- `ocu stop` left `tor.exe` running on Windows.
- `ocu config set` crashed on every call (it used a pydantic API on a dataclass).
- `ocu start -d` printed the wrong PID and reported success when the daemon had crashed.
- `ocu run` could start OpenCode before the proxy was listening.
- `ocu run` was bypassed by OpenCode 2.x's background service. OpenCode is now launched with `--standalone`.
- AutoResume treated "no local health port" as a lockout on every poll and deleted files in OpenCode's data directories.
- Library modules no longer override the application's logging configuration on import.
- Direct-lane tunnels race IPv6 and IPv4 (Happy Eyeballs) instead of waiting about 2 seconds on a refused address.
- One shared TLS context for upstream clients (about 0.7 s saved on the first request after each rotation).

[Unreleased]: https://github.com/mithun50/opencode-unlimited/compare/v2026.11.29...HEAD
[2026.11.29]: https://github.com/mithun50/opencode-unlimited/compare/v0.1.0...v2026.11.29
[0.1.0]: https://github.com/mithun50/opencode-unlimited/releases/tag/v0.1.0
