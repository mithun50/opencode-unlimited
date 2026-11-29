# Tor setup

[Back to README](https://github.com/mithun50/opencode-unlimited/blob/main/README.md)

## Check

```bash
ocu tor status
```

This shows whether a Tor binary was found, its version, whether its folder is on your PATH, and whether anything is listening on `127.0.0.1:9050`.

`ocu` looks for Tor in this order:

1. `tor` / `tor.exe` on PATH
2. the bundle installed by `ocu tor install`
3. Tor Browser (`Desktop\Tor Browser\...` on Windows) and the usual system paths on macOS/Linux

## Install

```bash
ocu tor install            # asks before each step
ocu tor install -y         # no prompts
ocu tor install --no-path  # don't touch PATH
ocu tor install --force    # reinstall even if Tor is found
```

`ocu start` and `ocu run` also offer the install when the Tor lane is enabled and Tor is missing. They only ask in an interactive terminal. Background runs simply skip the Tor lane.

### Windows

1. Reads the stable Tor Expert Bundle link for your architecture from [download.torproject.org/tor](https://download.torproject.org/tor/). Alpha builds are skipped.
2. Downloads `sha256sums-signed-build.txt` for that version from `dist.torproject.org` and checks the bundle's SHA-256 against it. A mismatch aborts the install.
3. Extracts the archive (with path-traversal protection) to `%LOCALAPPDATA%\opencode-unlimited\tor`. `tor.exe` ends up in `...\tor\tor\tor.exe`.
4. Asks to add `...\tor\tor` to your **user** PATH.

PATH details:

- Only `HKCU\Environment\Path` is changed, never the system PATH. No admin rights are needed.
- The value is appended, and the existing registry type (`REG_EXPAND_SZ` or `REG_SZ`) is kept. `setx` is not used because it truncates PATH at 1024 characters.
- Running it twice does nothing the second time (case and trailing slashes are ignored when comparing).
- A `WM_SETTINGCHANGE` broadcast tells Explorer about the change. **Open a new terminal** to get the updated PATH. Terminals that are already open keep the old one.
- `ocu` finds the bundle even if you skip PATH. PATH only matters if you want to run `tor` yourself.

To add an already-installed Tor to PATH later: `ocu tor path`.

To undo: remove the entry under *Settings > System > About > Advanced system settings > Environment Variables > User variables > Path*, and delete `%LOCALAPPDATA%\opencode-unlimited\tor`.

### macOS, Linux, Termux

`ocu tor install` lists the package managers it finds (`pkg` on Termux, `brew`, `apt-get`, `dnf`, `pacman`) and runs the one you pick, using `sudo` where needed. It can also install the official bundle into `~/.local/share/opencode-unlimited/tor` (Linux) or `~/Library/Application Support/opencode-unlimited/tor` (macOS) without root. In that case it prints the `export PATH=...` line to add to your shell profile.

## How ocu runs Tor

- If a SOCKS5 server already answers on `127.0.0.1:9050` (a system Tor service, for example), `ocu` uses it and doesn't start another.
- Otherwise `ocu` starts Tor with a generated `torrc`:
  - `SocksPort 127.0.0.1:9050`, `ControlPort 127.0.0.1:9051`, `CookieAuthentication 1`
  - a persistent `DataDirectory` in the config dir, so later starts bootstrap in seconds
  - `GeoIPFile` / `GeoIPv6File` from the bundle when present
  - `__OwningControllerProcess <ocu pid>`, so Tor exits when `ocu` exits, even after a crash
- Bootstrap fails if progress stalls for 90 s, or after 5 minutes in total. The first bootstrap with an empty data directory is the slow one.
- `ocu stop` stops the daemon together with the Tor it started.

## New circuit

```bash
ocu tor renew
```

This sends `NEWNYM` to the control port of the running Tor and waits 5 seconds for new circuits.
