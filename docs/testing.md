# Testing

[Back to README](https://github.com/mithun50/opencode-unlimited/blob/main/README.md)

```bash
pip install -e ".[dev,dashboard]"
pytest
```

The suite runs entirely on localhost and needs no internet access, Tor, or WARP. It starts its own upstream servers, SOCKS5 servers, and a throwaway certificate authority (via [`trustme`](https://pypi.org/project/trustme/)).

## What is covered

| File | Covers |
|---|---|
| [`test_network_flow.py`](https://github.com/mithun50/opencode-unlimited/blob/main/tests/test_network_flow.py) | End-to-end flow: real TLS inside CONNECT tunnels with streamed SSE, SOCKS5 lanes, TLS not terminated by the proxy, 5 MB uploads/downloads, 80 concurrent requests, per-lane 429 with rotation that sticks, 429 on every lane, 429 inside HTTPS (passed through), a lane dying mid-session, client disconnects, malformed requests, the real `run_stack` wiring |
| [`test_zen_proxy_tunnel.py`](https://github.com/mithun50/opencode-unlimited/blob/main/tests/test_zen_proxy_tunnel.py) | CONNECT direct and via SOCKS5, failover, 502/400 cases, host:port parsing, streaming, redirects, request bodies, header stripping |
| [`test_zen_proxy.py`](https://github.com/mithun50/opencode-unlimited/blob/main/tests/test_zen_proxy.py) | Plain-HTTP forwarding, 429 guard callback and retry, single rotation per 429, `Retry-After` parsing |
| [`test_proxy_chain.py`](https://github.com/mithun50/opencode-unlimited/blob/main/tests/test_proxy_chain.py), [`test_lane_config.py`](https://github.com/mithun50/opencode-unlimited/blob/main/tests/test_lane_config.py) | Lane order, aliases, enable flags, rotation, health counters, disabling lanes |
| [`test_tor.py`](https://github.com/mithun50/opencode-unlimited/blob/main/tests/test_tor.py) | Bundle link parsing, checksum handling, install against a fake server (mismatch and path traversal rejected), Windows PATH editing against a fake registry, torrc quoting, reuse of an existing Tor |
| [`test_daemon.py`](https://github.com/mithun50/opencode-unlimited/blob/main/tests/test_daemon.py) | Daemon spawn: crash and timeout detection, PID from the PID file, Tor tied to the ocu process |
| [`test_cli.py`](https://github.com/mithun50/opencode-unlimited/blob/main/tests/test_cli.py) | `ocu config set`, `ocu tor status`, the Tor install prompt |
| [`test_launcher.py`](https://github.com/mithun50/opencode-unlimited/blob/main/tests/test_launcher.py) | `--standalone` injection and proxy environment for OpenCode |

The Windows PATH tests never touch the real registry.

## Manual end-to-end checks

These use the real network and are not part of `pytest`.

**Tor lane**

```bash
ocu tor install --no-path
ocu config set lanes_priority "tor,clean"
ocu start -d --no-warp
curl -x http://127.0.0.1:8877 https://check.torproject.org/api/ip   # {"IsTor":true,...}
ocu stop
ocu config set lanes_priority "clean,warp,tor"
```

**OpenCode through the proxy**

```bash
ocu start -d --no-warp -v
HTTPS_PROXY=http://127.0.0.1:8877 HTTP_PROXY=http://127.0.0.1:8877 \
  opencode run --standalone "Reply with OK"
grep CONNECT ~/.config/opencode-unlimited/ocu.log   # CONNECT models.opencode.ai:443 / opencode.ai:443
ocu stop
```

On Windows, the log is `%APPDATA%\opencode-unlimited\ocu.log`. `-v` enables the debug log lines that show each CONNECT.

Without `--standalone`, OpenCode 2.x sends the request through its background service, and nothing appears in the proxy log.
