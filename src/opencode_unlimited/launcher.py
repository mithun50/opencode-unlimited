"""
launcher.py - Cross-platform OpenCode detection, installation & launcher.

Locates OpenCode (CLI or Desktop) on Windows, macOS, and Linux.
If not found, offers an interactive prompt to install CLI, Desktop, or
specify a custom binary path, then launches OpenCode routed through ZenProxy.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

OPENCODE_DOWNLOAD_URL = "https://opencode.ai/download"


def find_opencode_cli(custom_path: str = "") -> Optional[str]:
    """Locate the `opencode` CLI binary on the current OS."""
    if custom_path:
        p = Path(custom_path).expanduser()
        if p.is_file():
            return str(p)

    candidates = ["opencode"]
    if sys.platform == "win32":
        candidates = ["opencode.exe", "opencode.cmd", "opencode"]

    for name in candidates:
        found = shutil.which(name)
        if found:
            return found

    home = Path.home()
    extra_paths: List[Path] = []
    if sys.platform == "win32":
        appdata = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
        localappdata = Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local"))
        extra_paths += [
            appdata / "npm" / "opencode.cmd",
            home / ".opencode" / "bin" / "opencode.exe",
            localappdata / "Programs" / "opencode" / "opencode.exe",
        ]
    else:
        extra_paths += [
            home / ".opencode" / "bin" / "opencode",
            home / ".local" / "bin" / "opencode",
            Path("/usr/local/bin/opencode"),
            Path("/opt/homebrew/bin/opencode"),
        ]

    for path in extra_paths:
        if path.is_file():
            return str(path)

    return None


def find_opencode_desktop(custom_path: str = "") -> Optional[Path]:
    """Locate the OpenCode Desktop application on Windows, macOS, or Linux."""
    if custom_path:
        p = Path(custom_path).expanduser()
        if p.exists():
            return p

    home = Path.home()

    if sys.platform == "win32":
        localappdata = Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local"))
        program_files = Path(os.environ.get("ProgramFiles", "C:\\Program Files"))
        candidates = [
            localappdata / "Programs" / "opencode" / "OpenCode.exe",
            localappdata / "Programs" / "OpenCode" / "OpenCode.exe",
            localappdata / "opencode" / "OpenCode.exe",
            program_files / "OpenCode" / "OpenCode.exe",
        ]
        for p in candidates:
            if p.is_file():
                return p
    elif sys.platform == "darwin":
        candidates = [
            Path("/Applications/OpenCode.app"),
            home / "Applications" / "OpenCode.app",
        ]
        for p in candidates:
            if p.exists():
                return p
    else:
        for name in ("opencode-desktop", "OpenCode", "opencode-app"):
            found = shutil.which(name)
            if found:
                return Path(found)

    return None


def detect_opencode(cfg=None) -> Dict[str, Optional[str]]:
    """Return detected paths for OpenCode CLI and Desktop."""
    cli_custom = getattr(cfg, "opencode_cli_path", "") if cfg else ""
    desk_custom = getattr(cfg, "opencode_desktop_path", "") if cfg else ""
    cli = find_opencode_cli(cli_custom)
    desk = find_opencode_desktop(desk_custom)
    return {
        "cli": cli,
        "desktop": str(desk) if desk else None,
    }


def print_detection_table(detected: Dict[str, Optional[str]]) -> None:
    """Print a Rich table showing which OpenCode targets are installed."""
    table = Table(title="OpenCode Detection", show_lines=True)
    table.add_column("Target", style="cyan")
    table.add_column("Status")
    table.add_column("Path", style="dim")

    cli_path = detected.get("cli")
    desk_path = detected.get("desktop")

    table.add_row(
        "OpenCode CLI",
        "[green]Found[/green]" if cli_path else "[yellow]Not Found[/yellow]",
        cli_path or "--",
    )
    table.add_row(
        "OpenCode Desktop",
        "[green]Found[/green]" if desk_path else "[yellow]Not Found[/yellow]",
        desk_path or "--",
    )
    console.print(table)


def install_opencode_cli() -> bool:
    """Attempt to install OpenCode CLI using the best available method on this OS."""
    npm = shutil.which("npm")
    brew = shutil.which("brew")
    curl = shutil.which("curl")

    methods: List[Tuple[str, List[str]]] = []
    if sys.platform != "win32" and brew:
        methods.append(("Homebrew (brew install anomalyco/tap/opencode)", ["brew", "install", "anomalyco/tap/opencode"]))
    if npm:
        methods.append(("npm (npm install -g opencode-ai)", [npm, "install", "-g", "opencode-ai"]))
    if sys.platform != "win32" and curl:
        methods.append(("Official install script (curl -fsSL https://opencode.ai/install | bash)", ["bash", "-c", "curl -fsSL https://opencode.ai/install | bash"]))
    if sys.platform == "win32":
        scoop = shutil.which("scoop")
        choco = shutil.which("choco")
        if scoop:
            methods.append(("Scoop (scoop install opencode)", [scoop, "install", "opencode"]))
        if choco:
            methods.append(("Chocolatey (choco install opencode -y)", [choco, "install", "opencode", "-y"]))

    if not methods:
        console.print(
            "[red]No supported package manager found (npm, brew, curl, scoop, choco).[/red]\n"
            f"Please install OpenCode manually from [link={OPENCODE_DOWNLOAD_URL}]{OPENCODE_DOWNLOAD_URL}[/link]."
        )
        return False

    console.print("\n[bold cyan]Available OpenCode CLI install methods:[/bold cyan]")
    for idx, (label, _) in enumerate(methods, start=1):
        console.print(f"  [bold]{idx}.[/bold] {label}")

    choice = typer.prompt("Select install method", default="1")
    try:
        idx = int(choice) - 1
        if idx < 0 or idx >= len(methods):
            raise ValueError
    except ValueError:
        console.print("[red]Invalid selection.[/red]")
        return False

    label, cmd = methods[idx]
    console.print(f"[cyan]Running:[/cyan] {label}")
    result = subprocess.run(cmd)
    if result.returncode != 0:
        console.print(f"[red]Installer exited with code {result.returncode}.[/red]")
        return False

    return find_opencode_cli() is not None


def install_opencode_desktop() -> bool:
    """Install or guide installation of OpenCode Desktop for the current OS."""
    brew = shutil.which("brew")
    winget = shutil.which("winget")

    if sys.platform == "darwin" and brew:
        if typer.confirm("Install OpenCode Desktop via Homebrew (`brew install --cask opencode`)?", default=True):
            res = subprocess.run([brew, "install", "--cask", "opencode"])
            if res.returncode == 0 and find_opencode_desktop() is not None:
                return True

    if sys.platform == "win32" and winget:
        if typer.confirm("Try installing OpenCode Desktop via winget?", default=True):
            res = subprocess.run([winget, "install", "--id", "SST.opencode", "-e"])
            if res.returncode == 0 and find_opencode_desktop() is not None:
                return True

    console.print(Panel.fit(
        f"Open [link={OPENCODE_DOWNLOAD_URL}]{OPENCODE_DOWNLOAD_URL}[/link] to download the OpenCode Desktop installer for your OS\n"
        "(.exe/.msi on Windows, .dmg on macOS, .deb/.AppImage on Debian/Ubuntu/Linux).",
        title="OpenCode Desktop Download",
        border_style="cyan",
    ))
    if typer.confirm("Open download page in your browser?", default=True):
        webbrowser.open(OPENCODE_DOWNLOAD_URL)
    return find_opencode_desktop() is not None


def prompt_and_install_opencode(cfg, save_fn, *, prefer_desktop: bool = False) -> Optional[bool]:
    """
    Detect OpenCode; if missing, interactively ask the user whether to install
    OpenCode CLI, OpenCode Desktop, or provide a custom path.

    Returns:
        True  -> launch Desktop
        False -> launch CLI
        None  -> user cancelled
    """
    detected = detect_opencode(cfg)
    has_cli = detected["cli"] is not None
    has_desk = detected["desktop"] is not None

    if prefer_desktop and has_desk:
        return True
    if not prefer_desktop and has_cli:
        return False

    # If one is missing but the other exists, offer to use the other or install
    print_detection_table(detected)

    if not has_cli and not has_desk:
        console.print("[yellow]OpenCode is not installed or not found on PATH.[/yellow]")
        if not typer.confirm("Would you like to install or configure OpenCode now?", default=True):
            return None
    else:
        missing = "Desktop" if prefer_desktop else "CLI"
        other = "CLI" if prefer_desktop else "Desktop"
        console.print(f"[yellow]OpenCode {missing} was not found, but {other} is installed.[/yellow]")
        if typer.confirm(f"Launch OpenCode {other} instead?", default=True):
            return not prefer_desktop

    console.print("\n[bold]Which OpenCode version do you want?[/bold]")
    console.print("  [bold]1.[/bold] OpenCode CLI (terminal agent)")
    console.print("  [bold]2.[/bold] OpenCode Desktop (GUI app)")
    console.print("  [bold]3.[/bold] Other / Custom binary path")
    console.print("  [bold]4.[/bold] Cancel")

    choice = typer.prompt("Choose an option [1-4]", default="1").strip()

    if choice == "1":
        if install_opencode_cli():
            console.print("[green]OpenCode CLI installed successfully.[/green]")
            return False
        return None
    elif choice == "2":
        if install_opencode_desktop():
            console.print("[green]OpenCode Desktop installed successfully.[/green]")
            return True
        console.print("[yellow]Re-run `ocu run --desktop` once Desktop installation finishes.[/yellow]")
        return None
    elif choice == "3":
        custom = typer.prompt("Enter full path to OpenCode binary").strip().strip('"')
        p = Path(custom).expanduser()
        if not p.exists():
            console.print(f"[red]Path does not exist:[/red] {p}")
            return None
        is_desk = typer.confirm("Is this a Desktop GUI app (instead of CLI)?", default=False)
        if is_desk:
            cfg.opencode_desktop_path = str(p)
        else:
            cfg.opencode_cli_path = str(p)
        save_fn(cfg)
        console.print("[green]Saved custom OpenCode path to config.[/green]")
        return is_desk
    else:
        return None


def build_proxy_env(
    proxy_port: int,
    base_env: Optional[Dict[str, str]] = None,
) -> Dict[str, str]:
    """Return a copy of the environment configured to route through ZenProxy."""
    env = dict(base_env if base_env is not None else os.environ)
    proxy_url = f"http://127.0.0.1:{proxy_port}"
    env["HTTP_PROXY"] = proxy_url
    env["HTTPS_PROXY"] = proxy_url
    env["ALL_PROXY"] = proxy_url
    env["http_proxy"] = proxy_url
    env["https_proxy"] = proxy_url
    env["all_proxy"] = proxy_url
    env.setdefault("NO_PROXY", "localhost,127.0.0.1,::1")
    env.setdefault("no_proxy", "localhost,127.0.0.1,::1")
    return env


def launch_opencode(
    proxy_port: int,
    extra_args: Optional[List[str]] = None,
    *,
    desktop: bool = False,
    cfg=None,
) -> int:
    """
    Launch OpenCode (CLI in foreground, or Desktop detached) with proxy env vars.
    Returns process exit code (0 on desktop launch).
    """
    env = build_proxy_env(proxy_port)
    args = list(extra_args or [])

    if desktop:
        desk_custom = getattr(cfg, "opencode_desktop_path", "") if cfg else ""
        app_path = find_opencode_desktop(desk_custom)
        if app_path is None:
            raise FileNotFoundError(
                "OpenCode Desktop was not found. Install it or omit --desktop to launch the CLI."
            )
        if sys.platform == "darwin" and app_path.suffix == ".app":
            cmd = ["open", "-a", str(app_path)]
            if args:
                cmd += ["--args", *args]
            subprocess.Popen(cmd, env=env, start_new_session=True)
        else:
            kwargs: dict = {"env": env}
            if sys.platform == "win32":
                kwargs["creationflags"] = (
                    getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
                    | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
                )
            else:
                kwargs["start_new_session"] = True
            subprocess.Popen([str(app_path), *args], **kwargs)
        return 0

    cli_custom = getattr(cfg, "opencode_cli_path", "") if cfg else ""
    cli_bin = find_opencode_cli(cli_custom)
    if cli_bin is None:
        raise FileNotFoundError(
            "OpenCode CLI ('opencode') was not found in PATH. "
            "Install OpenCode or pass --desktop to launch OpenCode Desktop."
        )

    proc = subprocess.run([cli_bin, *with_private_server(args)], env=env)
    return proc.returncode


def with_private_server(args: List[str]) -> List[str]:
    """
    Add ``--standalone`` so OpenCode makes its API calls from a process that
    inherits our proxy environment.

    OpenCode 2.x hands work to a long-lived background service by default.
    That service was started without HTTP(S)_PROXY, so setting the proxy on
    the CLI process alone sent all traffic around ocu (verified with
    opencode v2.0.31: no CONNECT reached the proxy until --standalone).

    Only the TUI (no subcommand) and ``run`` are changed; other subcommands
    and explicit ``--server`` / ``--standalone`` choices are left as is.
    """
    if any(a == "--standalone" or a == "--server" or a.startswith("--server=") for a in args):
        return list(args)
    if not args or args[0].startswith("-"):
        return ["--standalone", *args]
    if args[0] == "run":
        return ["run", "--standalone", *args[1:]]
    return list(args)
