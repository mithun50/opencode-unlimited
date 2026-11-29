# Configuration

[Back to README](https://github.com/mithun50/opencode-unlimited/blob/main/README.md)

`ocu` reads `config.toml` from the config directory:

| Platform | Path |
|---|---|
| Linux | `~/.config/opencode-unlimited/config.toml` (or `$XDG_CONFIG_HOME`) |
| macOS | `~/Library/Application Support/opencode-unlimited/config.toml` |
| Windows | `%APPDATA%\opencode-unlimited\config.toml` |

A missing file means defaults. Unknown keys are ignored. An unreadable file falls back to defaults and logs a warning.

## Keys

| Key | Type | Default | Meaning |
|---|---|---|---|
| `proxy_port` | int 1-65535 | `8877` | Port the proxy listens on (`127.0.0.1` only) |
| `dashboard_port` | int 1-65535 | `7979` | Port for `ocu dashboard` / `--dashboard` |
| `enable_warp` | bool | `true` | Use the WARP lane |
| `enable_tor` | bool | `true` | Use the Tor lane (and offer to install Tor) |
| `enable_clean_endpoints` | bool | `true` | Use the clean-endpoint lane |
| `auto_resume` | bool | `true` | Run AutoResume when a rate-limit event is recorded |
| `log_level` | `DEBUG` `INFO` `WARNING` `ERROR` `CRITICAL` | `INFO` | Log level |
| `lanes_priority` | list of lane names | `["clean", "warp", "tor"]` | Lane order. Lanes not listed are appended. |
| `opencode_api_host` | string | `api.opencode.ai` | Host used for lane health checks |
| `opencode_cli_path` | string | `""` | Custom path to the `opencode` binary |
| `opencode_desktop_path` | string | `""` | Custom path to OpenCode Desktop |

Valid lane names: `clean`, `clean_endpoint`, `direct`, `warp`, `tor`.

## Changing values

```bash
ocu config show
ocu config set proxy_port 9000
ocu config set enable_tor off            # true/false, on/off, yes/no, 1/0
ocu config set lanes_priority "tor,clean"
ocu config set lanes_priority '["tor","clean"]'
ocu config reset
```

`ocu config set` validates the value before saving it. For example, a port outside 1-65535 or an unknown lane name is rejected.

`ocu start` and `ocu run` save their `--proxy-port`, `--no-tor`, and `--no-warp` options to the config.

## WARP

The WARP lane expects a SOCKS5 proxy on `127.0.0.1:40000`. WARP only provides that in proxy mode. See Cloudflare's [WARP modes documentation](https://developers.cloudflare.com/cloudflare-one/connections/connect-devices/warp/configure-warp/warp-modes/). If WARP isn't running in proxy mode, set `enable_warp = false`.
