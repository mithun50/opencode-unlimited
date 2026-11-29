"""
tor_installer.py - Locate, install, and put Tor on PATH.

* :func:`find_tor_binary` looks on PATH, in ocu's own install directory, and
  in common Tor Browser locations.
* :func:`install_tor_bundle` downloads the official Tor Expert Bundle from
  dist.torproject.org, checks its SHA-256 against the published
  ``sha256sums-signed-build.txt``, and extracts it into ocu's data directory.
* :func:`add_to_user_path` appends a directory to the Windows *user* PATH
  (HKCU\\Environment) without touching the system PATH.
* :func:`package_manager_options` lists native installs on macOS/Linux/Termux.

Note: the checksum file is fetched over HTTPS from the same server, so it
guards against corrupted or truncated downloads. It is not a substitute for
verifying the GPG signature (``.asc``) if you need protection against a
compromised mirror.
"""

from __future__ import annotations

import hashlib
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from typing import Callable, Optional

import httpx

log = logging.getLogger(__name__)

TOR_DOWNLOAD_PAGE = "https://download.torproject.org/tor/"
TOR_DIST_BASE = "https://dist.torproject.org/torbrowser"
CHECKSUM_FILE = "sha256sums-signed-build.txt"

_BINARY = "tor.exe" if sys.platform == "win32" else "tor"


def _data_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        xdg = os.environ.get("XDG_DATA_HOME", "")
        base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / "opencode-unlimited"


INSTALL_DIR: Path = _data_dir() / "tor"
"""Where :func:`install_tor_bundle` extracts the expert bundle."""


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def bundled_binary(install_dir: Path = INSTALL_DIR) -> Path:
    """Path of tor inside an extracted expert bundle (``tor/tor.exe``)."""
    return install_dir / "tor" / _BINARY


def _candidate_paths() -> list[Path]:
    paths = [bundled_binary()]
    if sys.platform == "win32":
        home = Path.home()
        tb = Path("Browser") / "TorBrowser" / "Tor" / "tor.exe"
        for desktop in (home / "Desktop", home / "OneDrive" / "Desktop"):
            paths.append(desktop / "Tor Browser" / tb)
        local = Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local"))
        paths.append(local / "Tor Browser" / tb)
    elif sys.platform == "darwin":
        paths += [Path("/opt/homebrew/bin/tor"), Path("/usr/local/bin/tor")]
    else:
        paths += [Path("/usr/bin/tor"), Path("/usr/local/bin/tor")]
    return paths


def find_tor_binary() -> Optional[str]:
    """Return the full path to a tor binary, or None if Tor isn't installed."""
    found = shutil.which(_BINARY) or shutil.which("tor")
    if found:
        return found
    for p in _candidate_paths():
        if p.is_file():
            return str(p)
    return None


def tor_version(binary: str) -> Optional[str]:
    """First line of ``tor --version``, or None if it can't be run."""
    try:
        out = subprocess.run(
            [binary, "--version"], capture_output=True, text=True, timeout=15
        )
    except (OSError, subprocess.SubprocessError):
        return None
    line = (out.stdout or out.stderr).strip().splitlines()
    return line[0] if line else None


# ---------------------------------------------------------------------------
# Official expert bundle download
# ---------------------------------------------------------------------------


def bundle_platform() -> Optional[str]:
    """Expert-bundle platform tag for this machine, e.g. ``windows-x86_64``."""
    machine = platform.machine().lower()
    arch = {
        "amd64": "x86_64",
        "x86_64": "x86_64",
        "x64": "x86_64",
        "arm64": "aarch64",
        "aarch64": "aarch64",
        "x86": "i686",
        "i386": "i686",
        "i686": "i686",
    }.get(machine)
    if arch is None:
        return None
    if sys.platform == "win32":
        return f"windows-{arch}" if arch in {"x86_64", "i686"} else None
    if sys.platform == "darwin":
        return f"macos-{arch}" if arch in {"x86_64", "aarch64"} else None
    if sys.platform.startswith("linux"):
        return f"linux-{arch}" if arch in {"x86_64", "aarch64", "i686"} else None
    return None


def _version_key(v: str) -> tuple[int, ...]:
    return tuple(int(p) for p in v.split("."))


def parse_latest_stable(html: str, plat: str) -> Optional[tuple[str, str]]:
    """
    Find the newest *stable* expert bundle for *plat* on the download page.
    Alpha builds (e.g. ``16.0a14``) are skipped. Returns ``(version, url)``.
    """
    pattern = re.compile(
        r"https://dist\.torproject\.org/torbrowser/(?P<v>[0-9][0-9a-z.]*)/"
        r"tor-expert-bundle-" + re.escape(plat) + r"-(?P=v)\.tar\.gz(?![.\w])"
    )
    stable = {
        m.group("v"): m.group(0)
        for m in pattern.finditer(html)
        if re.fullmatch(r"\d+(\.\d+)+", m.group("v"))
    }
    if not stable:
        return None
    version = max(stable, key=_version_key)
    return version, stable[version]


def parse_checksum(sums_text: str, filename: str) -> Optional[str]:
    """Return the SHA-256 for *filename* from a ``sha256sum``-style listing."""
    for line in sums_text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") == filename:
            digest = parts[0].lower()
            if re.fullmatch(r"[0-9a-f]{64}", digest):
                return digest
    return None


def _safe_extract(archive: Path, dest: Path) -> None:
    with tarfile.open(archive, "r:gz") as tar:
        if hasattr(tarfile, "data_filter"):
            tar.extractall(dest, filter="data")
            return
        # Python without extraction filters: reject anything escaping dest.
        root = dest.resolve()
        for member in tar.getmembers():
            target = (dest / member.name).resolve()
            if root not in target.parents and target != root:
                raise RuntimeError(f"Unsafe path in archive: {member.name}")
            if member.issym() or member.islnk():
                raise RuntimeError(f"Links are not allowed in archive: {member.name}")
        tar.extractall(dest)  # noqa: S202 - members validated above


def install_tor_bundle(
    install_dir: Path = INSTALL_DIR,
    *,
    progress: Optional[Callable[[int, Optional[int]], None]] = None,
    client: Optional[httpx.Client] = None,
) -> Path:
    """
    Download, verify, and extract the latest stable Tor Expert Bundle.

    Returns the path to the tor binary. Raises ``RuntimeError`` on any
    failure (unsupported platform, page format change, checksum mismatch).
    """
    plat = bundle_platform()
    if plat is None:
        raise RuntimeError(
            f"No official Tor Expert Bundle for {sys.platform}/{platform.machine()}."
        )

    own_client = client is None
    http = client or httpx.Client(timeout=60.0, follow_redirects=True, trust_env=True)
    try:
        page = http.get(TOR_DOWNLOAD_PAGE)
        page.raise_for_status()
        found = parse_latest_stable(page.text, plat)
        if found is None:
            raise RuntimeError(
                f"Could not find a stable expert bundle for {plat} on {TOR_DOWNLOAD_PAGE}."
            )
        version, url = found
        filename = url.rsplit("/", 1)[1]

        sums = http.get(f"{TOR_DIST_BASE}/{version}/{CHECKSUM_FILE}")
        sums.raise_for_status()
        expected = parse_checksum(sums.text, filename)
        if expected is None:
            raise RuntimeError(f"{filename} is not listed in {CHECKSUM_FILE}.")

        log.info("Downloading Tor %s from %s", version, url)
        with tempfile.TemporaryDirectory(prefix="ocu_tor_dl_") as tmp:
            archive = Path(tmp) / filename
            digest = hashlib.sha256()
            with http.stream("GET", url) as resp:
                resp.raise_for_status()
                total = int(resp.headers.get("content-length", 0)) or None
                done = 0
                with archive.open("wb") as fh:
                    for chunk in resp.iter_bytes():
                        fh.write(chunk)
                        digest.update(chunk)
                        done += len(chunk)
                        if progress:
                            progress(done, total)

            actual = digest.hexdigest()
            if actual != expected:
                raise RuntimeError(
                    f"Checksum mismatch for {filename}: expected {expected}, got {actual}."
                )

            install_dir.mkdir(parents=True, exist_ok=True)
            try:
                _safe_extract(archive, install_dir)
            except PermissionError as exc:
                raise RuntimeError(
                    f"Could not write to {install_dir} ({exc}). Is Tor still running? Run `ocu stop` first."
                ) from exc
    finally:
        if own_client:
            http.close()

    binary = bundled_binary(install_dir)
    if not binary.is_file():
        raise RuntimeError(f"Bundle extracted, but {binary} is missing.")
    if sys.platform != "win32":
        binary.chmod(binary.stat().st_mode | 0o111)
    (install_dir / "VERSION").write_text(version, encoding="utf-8")
    return binary


# ---------------------------------------------------------------------------
# Native package managers (macOS / Linux / Termux)
# ---------------------------------------------------------------------------


def package_manager_options() -> list[tuple[str, list[str]]]:
    """Native install commands available on this machine, best first."""
    options: list[tuple[str, list[str]]] = []
    if sys.platform == "win32":
        return options
    if "com.termux" in os.environ.get("PREFIX", "") and shutil.which("pkg"):
        options.append(("Termux: pkg install tor", ["pkg", "install", "-y", "tor"]))
    if shutil.which("brew"):
        options.append(("Homebrew: brew install tor", ["brew", "install", "tor"]))
    sudo = ["sudo"] if shutil.which("sudo") and os.geteuid() != 0 else []  # type: ignore[attr-defined]
    if shutil.which("apt-get"):
        options.append(("APT: sudo apt-get install tor", [*sudo, "apt-get", "install", "-y", "tor"]))
    if shutil.which("dnf"):
        options.append(("DNF: sudo dnf install tor", [*sudo, "dnf", "install", "-y", "tor"]))
    if shutil.which("pacman"):
        options.append(("pacman: sudo pacman -S tor", [*sudo, "pacman", "-S", "--noconfirm", "tor"]))
    return options


# ---------------------------------------------------------------------------
# Windows user PATH
# ---------------------------------------------------------------------------


def _norm(p: str) -> str:
    return os.path.normcase(os.path.expandvars(p).rstrip("\\/"))


def path_contains(path_value: str, directory: str) -> bool:
    """True if *directory* is one of the ``;``-separated entries of *path_value*."""
    target = _norm(directory)
    return any(_norm(entry) == target for entry in path_value.split(os.pathsep) if entry)


def _broadcast_environment_change() -> None:
    """Tell Explorer and new terminals that the environment changed."""
    import ctypes
    from ctypes import wintypes

    result = wintypes.DWORD()
    ctypes.windll.user32.SendMessageTimeoutW(  # type: ignore[attr-defined]
        0xFFFF,  # HWND_BROADCAST
        0x001A,  # WM_SETTINGCHANGE
        0,
        "Environment",
        0x0002,  # SMTO_ABORTIFHUNG
        5000,
        ctypes.byref(result),
    )


def add_to_user_path(directory: str | Path) -> bool:
    """
    Append *directory* to the current user's PATH. Returns True if PATH was
    changed, False if it was already there.

    On Windows this edits ``HKCU\\Environment\\Path`` (keeping its registry
    type) and broadcasts ``WM_SETTINGCHANGE``. It does not use ``setx``,
    which truncates PATH at 1024 characters. The running process's PATH is
    updated too. On other platforms it raises ``NotImplementedError``.
    """
    directory = str(Path(directory))
    if sys.platform != "win32":
        raise NotImplementedError("Automatic PATH editing is only implemented for Windows.")

    import winreg

    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ | winreg.KEY_WRITE
    ) as key:
        try:
            current, kind = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            current, kind = "", winreg.REG_EXPAND_SZ
        if kind not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
            raise RuntimeError("User PATH has an unexpected registry type; not modifying it.")

        changed = not path_contains(current, directory)
        if changed:
            new_value = f"{current.rstrip(os.pathsep)}{os.pathsep}{directory}" if current else directory
            winreg.SetValueEx(key, "Path", 0, kind, new_value)

    if changed:
        try:
            _broadcast_environment_change()
        except Exception as exc:  # noqa: BLE001
            log.debug("WM_SETTINGCHANGE broadcast failed: %s", exc)

    if not path_contains(os.environ.get("PATH", ""), directory):
        os.environ["PATH"] = os.environ.get("PATH", "") + os.pathsep + directory
    return changed


def user_path_has(directory: str | Path) -> bool:
    """True if *directory* is on the persisted user PATH (Windows) or current PATH."""
    directory = str(Path(directory))
    if sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
                value, _ = winreg.QueryValueEx(key, "Path")
            if path_contains(value, directory):
                return True
        except FileNotFoundError:
            pass
    return path_contains(os.environ.get("PATH", ""), directory)
