# Architecture

[Back to README](https://github.com/mithun50/opencode-unlimited/blob/main/README.md)

## Components

| Module | Role |
|---|---|
| [`proxy/zen_proxy.py`](https://github.com/mithun50/opencode-unlimited/blob/main/src/opencode_unlimited/proxy/zen_proxy.py) | Local forward proxy on asyncio streams. Handles `CONNECT` tunnels and plain HTTP. |
| [`proxy/proxy_chain.py`](https://github.com/mithun50/opencode-unlimited/blob/main/src/opencode_unlimited/proxy/proxy_chain.py) | Lane order, health, failure counts, rotation. |
| [`guards/zen_guard.py`](https://github.com/mithun50/opencode-unlimited/blob/main/src/opencode_unlimited/guards/zen_guard.py) | Records 429 events (URL, lane, `Retry-After`) for status and the dashboard. |
| [`egress/tor_manager.py`](https://github.com/mithun50/opencode-unlimited/blob/main/src/opencode_unlimited/egress/tor_manager.py) | Starts, reuses, and stops Tor. |
| [`egress/tor_installer.py`](https://github.com/mithun50/opencode-unlimited/blob/main/src/opencode_unlimited/egress/tor_installer.py) | Finds and installs Tor, edits the Windows user PATH. |
| [`egress/warp_keeper.py`](https://github.com/mithun50/opencode-unlimited/blob/main/src/opencode_unlimited/egress/warp_keeper.py) | Connects Cloudflare WARP through `warp-cli`. |
| [`daemon.py`](https://github.com/mithun50/opencode-unlimited/blob/main/src/opencode_unlimited/daemon.py) | Wires everything together (`run_stack`) and spawns the background process. |
| [`launcher.py`](https://github.com/mithun50/opencode-unlimited/blob/main/src/opencode_unlimited/launcher.py) | Finds/installs OpenCode and launches it with the proxy environment. |
| [`cli.py`](https://github.com/mithun50/opencode-unlimited/blob/main/src/opencode_unlimited/cli.py) | The `ocu` command (Typer). |

## Startup (`ocu start -d` / `ocu run`)

1. The CLI loads the config and, if the Tor lane is on and Tor is missing, offers to install it.
2. It spawns `python -m opencode_unlimited _serve` as a detached process and waits until the proxy port accepts connections (up to 330 s, because a cold Tor bootstrap can take minutes). If the child exits first, the CLI shows an error that points to the log.
3. `run_stack` in the child:
   - connects WARP if enabled and `warp-cli` exists
   - starts Tor if enabled (or reuses a SOCKS5 server already on `127.0.0.1:9050`)
   - removes WARP/Tor from rotation if they didn't come up
   - starts `ZenProxy` on `127.0.0.1:<proxy_port>`
4. `ocu run` then launches OpenCode with `HTTP(S)_PROXY` set and `--standalone`, so OpenCode's API calls come from a process that has the proxy settings.

## Request flow

### HTTPS (`CONNECT host:port`)

```
client --CONNECT--> ZenProxy
                      for lane in [current, next, ...]:
                          open TCP (direct, Happy Eyeballs) or SOCKS5 (hostname sent, DNS on the lane)
                          success -> mark_success, stop
                          failure -> mark_failed (rotate if current lane went unhealthy), try next
                      all failed -> 502
                    "200 Connection Established", then splice bytes both ways
```

The tunnel carries TLS end-to-end. `ocu` never sees the HTTP status inside it.

### Plain HTTP (absolute-form URL)

```
client --GET http://host/path--> ZenProxy
    attempt 1 on current lane (httpx, streaming)
        429            -> mark_failed, guard event, rotate, attempt 2
        transport error -> mark_failed, rotate, attempt 2
        otherwise       -> stream response to client
    attempt 2 result is returned as is (a second 429 goes to the client)
```

Hop-by-hop and identity headers (`X-Forwarded-For`, `X-Real-IP`, `Forwarded`, `Proxy-*`) are removed in both directions. Redirects are passed to the client, not followed.

## Lane health

- `mark_failed` increments a counter. After more than 3 failures the lane is unhealthy and skipped by `rotate()`.
- `mark_success` resets the counter, so only consecutive failures count.
- If every lane is unhealthy, `rotate()` resets all of them and starts again from the first lane.
- `disable_lane` removes a lane completely. `direct` can't be removed, so the rotation is never empty.

## Files written

| File | Location |
|---|---|
| Config | `<config dir>/config.toml` |
| Log | `<config dir>/ocu.log` |
| PID | `<config dir>/ocu.pid` |
| Tor data | `<config dir>/tor-data/` |
| Accounts | `<config dir>/accounts.json` |
| Tor bundle (installer) | Windows `%LOCALAPPDATA%\opencode-unlimited\tor`, macOS `~/Library/Application Support/opencode-unlimited/tor`, Linux `~/.local/share/opencode-unlimited/tor` |

`<config dir>` is `%APPDATA%\opencode-unlimited` on Windows, `~/Library/Application Support/opencode-unlimited` on macOS, and `~/.config/opencode-unlimited` on Linux.
