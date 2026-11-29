# Troubleshooting

[Back to README](https://github.com/mithun50/opencode-unlimited/blob/main/README.md)

Start with the log: `ocu logs -n 100`, or restart with `-v` for debug output (`ocu start -d -v`).

## `ocu` is not recognized after install (Windows)

pipx installs `ocu.exe` into `%USERPROFILE%\.local\bin`. Run `python -m pipx ensurepath` and **open a new terminal**.

## OpenCode works, but nothing goes through the proxy

OpenCode 2.x uses a background service that doesn't inherit `HTTP(S)_PROXY`. Use `ocu run`, which adds `--standalone`, or pass `--standalone` yourself. With `ocu start -d -v` running, the log should show `CONNECT ... via lane ...` lines.

## `ocu start -d` fails with "did not open port ... within 330s"

The proxy opens only after Tor and WARP startup. Check the log for Tor errors. To start without Tor: `ocu start -d --no-tor`.

## "exited with code N during startup"

The daemon crashed. A common cause is the port already being in use: `ocu stop`, or choose another port with `--proxy-port`.

## Tor: "Tor binary not found"

Run `ocu tor install`, or install Tor with your package manager. `ocu tor status` shows where `ocu` looked.

## Tor bootstrap is slow or fails

The first start downloads the Tor consensus and can take a minute or more. Later starts reuse it. If your network blocks Tor, bootstrap stalls and `ocu` gives up after 90 seconds without progress. Run without Tor (`--no-tor`) or configure Tor bridges yourself.

## `tor` works in `ocu` but not in my terminal

`ocu` finds its own bundle without PATH. To use `tor` directly, run `ocu tor path` and open a new terminal.

## 502 Bad Gateway

No lane could connect to the destination. Check your internet connection and `ocu lanes list`. A lane with `DOWN` has failed more than 3 times in a row.

## WARP lane always fails

The WARP lane needs WARP in proxy mode (SOCKS5 on `127.0.0.1:40000`). Otherwise disable it: `ocu lanes warp off`.

## Still stuck?

[Open an issue](https://github.com/mithun50/opencode-unlimited/issues/new/choose) with your OS, `ocu version`, and the relevant log lines (remove any tokens first).
