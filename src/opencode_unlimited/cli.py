"""
cli.py - Main Typer CLI application for opencode-unlimited.

Entry point: ocu
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
import time
from pathlib import Path
from typing import Optional

import typer
from rich import print as rprint
from rich.columns import Columns
from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.spinner import Spinner
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

from opencode_unlimited import __version__
from opencode_unlimited.config import load_config, reset_config, save_config
from opencode_unlimited.constants import (
    CONFIG_DIR,
    DEFAULT_DASHBOARD_PORT,
    DEFAULT_PROXY_PORT,
    LOG_FILE,
    PID_FILE,
)
from opencode_unlimited.pool.account_pool import AccountPool

console = Console()

# ---------------------------------------------------------------------------
# Top-level app
# ---------------------------------------------------------------------------

app = typer.Typer(
    name="ocu",
    help="OpenCode Unlimited - bypass rate limits with automatic egress rotation",
    no_args_is_help=True,
    rich_markup_mode="rich",
    pretty_exceptions_enable=False,
)

# ---------------------------------------------------------------------------
# Sub-command groups
# ---------------------------------------------------------------------------

config_app = typer.Typer(help="Manage ocu configuration", no_args_is_help=True)
lanes_app = typer.Typer(help="Manage egress lanes", no_args_is_help=True)
accounts_app = typer.Typer(help="Manage account pool", no_args_is_help=True)
tor_app = typer.Typer(help="Check, install, and manage Tor", no_args_is_help=True)

app.add_typer(config_app, name="config")
app.add_typer(lanes_app, name="lanes")
app.add_typer(accounts_app, name="accounts")
app.add_typer(tor_app, name="tor")

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _setup_logging(verbose: bool = False) -> None:
    """Configure logging to file + stderr if verbose."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    level = logging.DEBUG if verbose else logging.INFO
    handlers: list[logging.Handler] = [
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
    ]
    if verbose:
        handlers.append(logging.StreamHandler(sys.stderr))
    logging.basicConfig(level=level, handlers=handlers,
                        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")


def _write_pid() -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    PID_FILE.write_text(str(os.getpid()), encoding="utf-8")


def _delete_pid() -> None:
    if PID_FILE.exists():
        PID_FILE.unlink(missing_ok=True)


def _read_pid() -> Optional[int]:
    if not PID_FILE.exists():
        return None
    try:
        return int(PID_FILE.read_text(encoding="utf-8").strip())
    except ValueError:
        return None


def _is_running(pid: int) -> bool:
    """Check whether a process with *pid* is alive (cross-platform)."""
    try:
        if sys.platform == "win32":
            import ctypes
            handle = ctypes.windll.kernel32.OpenProcess(0x0400, False, pid)  # PROCESS_QUERY_INFORMATION
            if handle:
                ctypes.windll.kernel32.CloseHandle(handle)
                return True
            return False
        else:
            os.kill(pid, 0)
            return True
    except (ProcessLookupError, PermissionError, OSError):
        return False


def _kill_pid(pid: int) -> None:
    """Terminate a process by PID (cross-platform)."""
    try:
        if sys.platform == "win32":
            import subprocess

            # /T also kills child processes (tor.exe). TerminateProcess alone
            # left Tor running after `ocu stop`.
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                check=False,
            )
        else:
            os.kill(pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError) as exc:
        raise typer.Exit(1) from exc


def _status_panel() -> Panel:
    """Build a rich panel with live proxy/account status."""
    cfg = load_config()
    pid = _read_pid()
    running = pid is not None and _is_running(pid)

    # -- proxy status grid
    grid = Table.grid(expand=True, padding=(0, 2))
    grid.add_column(style="dim")
    grid.add_column()

    grid.add_row("Proxy Running:", "[green]YES[/green]" if running else "[red]NO[/red]")
    grid.add_row("PID:", str(pid) if pid else "--")
    grid.add_row("Proxy Port:", str(cfg.proxy_port))
    grid.add_row("WARP:", "[green]on[/green]" if cfg.enable_warp else "[dim]off[/dim]")
    grid.add_row("Tor:", "[green]on[/green]" if cfg.enable_tor else "[dim]off[/dim]")
    grid.add_row("Auto-Resume:", "[green]on[/green]" if cfg.auto_resume else "[dim]off[/dim]")

    pool = AccountPool()
    active_acc = pool.get_active()
    grid.add_row("Active Account:", active_acc.id[:8] + "..." if active_acc else "[dim]none[/dim]")

    return Panel(grid, title="[bold cyan]ocu status[/bold cyan]", border_style="cyan")


# ---------------------------------------------------------------------------
# ocu start
# ---------------------------------------------------------------------------


def _run_stack_in_background_thread(cfg, dashboard: bool) -> tuple:
    """Start the async proxy/guard/egress stack in a background thread."""
    import threading
    from opencode_unlimited.daemon import run_stack

    loop_holder: dict = {}
    ready = threading.Event()

    def _runner() -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        stop_event = asyncio.Event()
        loop_holder["loop"] = loop
        loop_holder["stop_event"] = stop_event
        ready.set()
        try:
            loop.run_until_complete(run_stack(cfg, dashboard=dashboard, stop_event=stop_event))
        finally:
            loop.close()

    thread = threading.Thread(target=_runner, daemon=True)
    thread.start()
    ready.wait(timeout=5.0)
    return thread, loop_holder


def _spawn_or_exit(spawn, proxy_port: int, **kwargs) -> int:
    """Start the background daemon with a spinner; exit cleanly if it fails."""
    try:
        with console.status("Starting proxy stack (first Tor bootstrap can take a minute)..."):
            return spawn(proxy_port, **kwargs)
    except RuntimeError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(1) from exc


@app.command()
def start(
    proxy_port: int = typer.Option(DEFAULT_PROXY_PORT, "--proxy-port", help="Local proxy port"),
    no_warp: bool = typer.Option(False, "--no-warp", help="Disable WARP lane"),
    no_tor: bool = typer.Option(False, "--no-tor", help="Disable Tor lane"),
    dashboard: bool = typer.Option(False, "--dashboard", help="Also launch the web dashboard"),
    daemon: bool = typer.Option(False, "--daemon", "-d", help="Run all proxies in the background and return"),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Verbose logging"),
) -> None:
    """Start the proxy, zen guard, and auto-resume services."""
    _setup_logging(verbose)
    cfg = load_config()
    cfg.proxy_port = proxy_port
    if no_warp:
        cfg.enable_warp = False
    if no_tor:
        cfg.enable_tor = False
    save_config(cfg)

    existing_pid = _read_pid()
    if existing_pid is not None and _is_running(existing_pid):
        console.print(f"[yellow]ocu is already running (PID {existing_pid}).[/yellow]")
        raise typer.Exit(0)

    _ensure_tor(cfg)

    if daemon:
        from opencode_unlimited.daemon import spawn_background_daemon

        pid = _spawn_or_exit(
            spawn_background_daemon,
            proxy_port,
            no_warp=no_warp,
            no_tor=no_tor,
            dashboard=dashboard,
            verbose=verbose,
        )
        console.print(Panel.fit(
            f"[bold green]OpenCode Unlimited v{__version__} running in background[/bold green]\n"
            f"PID: [cyan]{pid}[/cyan]  Proxy: [cyan]http://127.0.0.1:{proxy_port}[/cyan]\n"
            f"WARP={'on' if cfg.enable_warp else 'off'}  Tor={'on' if cfg.enable_tor else 'off'}\n"
            f"Run [bold]ocu run[/bold] to launch OpenCode through this proxy, or [bold]ocu stop[/bold] to stop.",
            border_style="green",
        ))
        return

    _write_pid()
    console.print(Panel.fit(
        f"[bold green]OpenCode Unlimited v{__version__} starting[/bold green]\n"
        f"Proxy on :[cyan]{proxy_port}[/cyan]  WARP={'on' if cfg.enable_warp else 'off'}  "
        f"Tor={'on' if cfg.enable_tor else 'off'}",
        border_style="green",
    ))

    if dashboard:
        console.print(
            f"[dim]Dashboard running at [link]http://localhost:{cfg.dashboard_port}[/link][/dim]"
        )

    thread, loop_holder = _run_stack_in_background_thread(cfg, dashboard=dashboard)

    # Live status loop
    try:
        with Live(console=console, refresh_per_second=1) as live:
            while thread.is_alive():
                live.update(_status_panel())
                time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        loop = loop_holder.get("loop")
        stop_event = loop_holder.get("stop_event")
        if loop is not None and stop_event is not None and not loop.is_closed():
            loop.call_soon_threadsafe(stop_event.set)
        thread.join(timeout=5.0)
        _delete_pid()
        console.print("\n[bold yellow]Stopped.[/bold yellow]")


@app.command("_serve", hidden=True)
def _serve(
    proxy_port: int = typer.Option(DEFAULT_PROXY_PORT, "--proxy-port"),
    no_warp: bool = typer.Option(False, "--no-warp"),
    no_tor: bool = typer.Option(False, "--no-tor"),
    dashboard: bool = typer.Option(False, "--dashboard"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """Internal background daemon entrypoint."""
    from opencode_unlimited.daemon import run_stack

    _setup_logging(verbose)
    cfg = load_config()
    cfg.proxy_port = proxy_port
    if no_warp:
        cfg.enable_warp = False
    if no_tor:
        cfg.enable_tor = False
    save_config(cfg)

    _write_pid()
    try:
        asyncio.run(run_stack(cfg, dashboard=dashboard))
    except KeyboardInterrupt:
        pass
    finally:
        _delete_pid()


# ---------------------------------------------------------------------------
# ocu run / ocu open
# ---------------------------------------------------------------------------


@app.command("setup")
def setup_opencode() -> None:
    """Detect installed OpenCode (CLI / Desktop) and interactively install or configure it."""
    from opencode_unlimited.launcher import (
        detect_opencode,
        print_detection_table,
        prompt_and_install_opencode,
    )

    cfg = load_config()
    detected = detect_opencode(cfg)
    print_detection_table(detected)

    if detected["cli"] or detected["desktop"]:
        if not typer.confirm("OpenCode is already detected. Re-run installer / change path?", default=False):
            return

    prompt_and_install_opencode(cfg, save_config, prefer_desktop=False)


@app.command("run")
def run_opencode(
    opencode_args: Optional[list[str]] = typer.Argument(
        None,
        help="Extra arguments forwarded to OpenCode (use -- before flags)",
    ),
    desktop: bool = typer.Option(False, "--desktop", help="Launch OpenCode Desktop instead of CLI"),
    proxy_port: int = typer.Option(DEFAULT_PROXY_PORT, "--proxy-port", help="Local proxy port"),
    no_warp: bool = typer.Option(False, "--no-warp", help="Disable WARP lane"),
    no_tor: bool = typer.Option(False, "--no-tor", help="Disable Tor lane"),
    dashboard: bool = typer.Option(False, "--dashboard", help="Also launch the web dashboard"),
    stop_on_exit: bool = typer.Option(False, "--stop-on-exit", help="Stop background proxy when OpenCode exits"),
) -> None:
    """Detect/install OpenCode if needed, start proxies in background, and launch OpenCode."""
    from opencode_unlimited.daemon import is_port_open, spawn_background_daemon
    from opencode_unlimited.launcher import launch_opencode, prompt_and_install_opencode

    cfg = load_config()
    cfg.proxy_port = proxy_port
    if no_warp:
        cfg.enable_warp = False
    if no_tor:
        cfg.enable_tor = False
    save_config(cfg)

    use_desktop = prompt_and_install_opencode(cfg, save_config, prefer_desktop=desktop)
    if use_desktop is None:
        console.print("[yellow]Aborted.[/yellow]")
        raise typer.Exit(1)

    _ensure_tor(cfg)

    started_here = False
    existing_pid = _read_pid()
    if existing_pid is None or not _is_running(existing_pid) or not is_port_open("127.0.0.1", proxy_port):
        console.print(f"[cyan]Starting ocu proxy stack in background on 127.0.0.1:{proxy_port}...[/cyan]")
        _spawn_or_exit(
            spawn_background_daemon,
            proxy_port,
            no_warp=no_warp,
            no_tor=no_tor,
            dashboard=dashboard,
        )
        started_here = True
    else:
        console.print(f"[dim]Using running ocu proxy on 127.0.0.1:{proxy_port} (PID {existing_pid})[/dim]")

    try:
        exit_code = launch_opencode(
            proxy_port,
            extra_args=list(opencode_args or []),
            desktop=use_desktop,
            cfg=cfg,
        )
    except FileNotFoundError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(1)
    finally:
        if stop_on_exit and started_here:
            pid = _read_pid()
            if pid is not None and _is_running(pid):
                _kill_pid(pid)
                _delete_pid()
                console.print("[yellow]Stopped background ocu proxy.[/yellow]")

    if exit_code != 0:
        raise typer.Exit(exit_code)


# ---------------------------------------------------------------------------
# ocu stop
# ---------------------------------------------------------------------------


@app.command()
def stop() -> None:
    """Kill the running ocu proxy process."""
    pid = _read_pid()
    if pid is None:
        console.print("[yellow]ocu is not running (no PID file found).[/yellow]")
        raise typer.Exit(0)
    if not _is_running(pid):
        console.print(f"[yellow]PID {pid} is not alive. Cleaning up PID file.[/yellow]")
        _delete_pid()
        raise typer.Exit(0)
    _kill_pid(pid)
    _delete_pid()
    console.print(f"[green]Stopped ocu (PID {pid}).[/green]")


# ---------------------------------------------------------------------------
# ocu status
# ---------------------------------------------------------------------------


@app.command()
def status() -> None:
    """Show proxy status, lane health, and active account."""
    console.print(_status_panel())

    # Lane table
    try:
        from opencode_unlimited.proxy.proxy_chain import ProxyChain
        cfg = load_config()
        pc = ProxyChain(cfg)
        console.print(pc.status_table())
    except Exception as exc:
        console.print(f"[dim]Lane info unavailable: {exc}[/dim]")

    # Account table
    try:
        pool = AccountPool()
        console.print(pool.status_table())
    except Exception as exc:
        console.print(f"[dim]Account pool unavailable: {exc}[/dim]")


# ---------------------------------------------------------------------------
# ocu config
# ---------------------------------------------------------------------------


@config_app.command("show")
def config_show() -> None:
    """Pretty-print current configuration."""
    cfg = load_config()
    table = Table(title="ocu Configuration", show_lines=True)
    table.add_column("Key", style="cyan")
    table.add_column("Value")

    for key, val in cfg.model_dump().items():
        table.add_row(key, str(val))

    console.print(table)


def _parse_list(value: str) -> list[str]:
    """Parse '["a","b"]' or 'a,b' into a list of strings."""
    import json

    text = value.strip()
    if text.startswith("["):
        parsed = json.loads(text)
        if not isinstance(parsed, list):
            raise ValueError("expected a JSON list")
        return [str(v) for v in parsed]
    return [part.strip() for part in text.split(",") if part.strip()]


@config_app.command("set")
def config_set(
    key: str = typer.Argument(..., help="Config key to update"),
    value: str = typer.Argument(..., help="New value"),
) -> None:
    """Update a single config key."""
    cfg = load_config()
    if not hasattr(cfg, key):
        console.print(f"[red]Unknown config key:[/red] {key!r}")
        raise typer.Exit(1)

    # OCUConfig.__setattr__ validates and coerces ports/bools/log level.
    # Lists (lanes_priority) are accepted as JSON or comma-separated text.
    try:
        coerced: object = value
        if isinstance(getattr(cfg, key), list):
            coerced = _parse_list(value)
        setattr(cfg, key, coerced)
        coerced = getattr(cfg, key)
    except (ValueError, TypeError) as exc:
        console.print(f"[red]Invalid value:[/red] {exc}")
        raise typer.Exit(1)

    save_config(cfg)
    console.print(f"[green]Set[/green] [cyan]{key}[/cyan] = {coerced!r}")


@config_app.command("reset")
def config_reset() -> None:
    """Reset configuration to built-in defaults."""
    reset_config()
    console.print("[green]Configuration reset to defaults.[/green]")


# ---------------------------------------------------------------------------
# ocu lanes
# ---------------------------------------------------------------------------


@lanes_app.command("list")
def lanes_list() -> None:
    """List all egress lanes and their health status."""
    try:
        from opencode_unlimited.proxy.proxy_chain import ProxyChain
        cfg = load_config()
        pc = ProxyChain(cfg)
        console.print(pc.status_table())
    except Exception as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(1)


@lanes_app.command("rotate")
def lanes_rotate() -> None:
    """Force an immediate egress lane rotation."""
    try:
        from opencode_unlimited.proxy.proxy_chain import ProxyChain
        cfg = load_config()
        pc = ProxyChain(cfg)
        new_lane = pc.rotate()
        console.print(f"[green]Rotated to lane:[/green] [cyan]{new_lane.value}[/cyan]")
    except Exception as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(1)


@lanes_app.command("warp")
def lanes_warp(
    state: str = typer.Argument(..., help="on or off"),
) -> None:
    """Enable or disable the WARP lane."""
    if state.lower() not in ("on", "off"):
        console.print("[red]State must be 'on' or 'off'.[/red]")
        raise typer.Exit(1)
    cfg = load_config()
    cfg.enable_warp = state.lower() == "on"
    save_config(cfg)
    console.print(f"WARP lane: [{'green' if cfg.enable_warp else 'dim'}]{state.upper()}[/{'green' if cfg.enable_warp else 'dim'}]")


@lanes_app.command("tor")
def lanes_tor(
    state: str = typer.Argument(..., help="on or off"),
) -> None:
    """Enable or disable the Tor lane."""
    if state.lower() not in ("on", "off"):
        console.print("[red]State must be 'on' or 'off'.[/red]")
        raise typer.Exit(1)
    cfg = load_config()
    cfg.enable_tor = state.lower() == "on"
    save_config(cfg)
    console.print(f"Tor lane: [{'green' if cfg.enable_tor else 'dim'}]{state.upper()}[/{'green' if cfg.enable_tor else 'dim'}]")


# ---------------------------------------------------------------------------
# ocu logs
# ---------------------------------------------------------------------------


@app.command()
def logs(
    follow: bool = typer.Option(False, "--follow", "-f", help="Tail log output"),
    lines: int = typer.Option(50, "--lines", "-n", help="Number of lines to show"),
) -> None:
    """Display or tail the ocu log file."""
    if not LOG_FILE.exists():
        console.print("[yellow]Log file not found. Has ocu been started yet?[/yellow]")
        raise typer.Exit(0)

    def _tail(n: int) -> list[str]:
        text = LOG_FILE.read_text(encoding="utf-8", errors="replace")
        return text.splitlines()[-n:]

    if not follow:
        content = "\n".join(_tail(lines))
        console.print(Syntax(content, "log", theme="monokai", line_numbers=True))
        return

    try:
        with open(LOG_FILE, encoding="utf-8", errors="replace") as fh:
            # Seek to tail position
            fh.seek(0, 2)
            pos = max(0, fh.tell() - 8192)
            fh.seek(pos)
            # Print last N lines
            buf = fh.read().splitlines()
            for line in buf[-lines:]:
                console.print(line)
            # Follow new lines
            while True:
                line = fh.readline()
                if line:
                    console.print(line.rstrip())
                else:
                    time.sleep(0.25)
    except KeyboardInterrupt:
        console.print("\n[bold yellow]Stopped following logs.[/bold yellow]")


# ---------------------------------------------------------------------------
# ocu accounts
# ---------------------------------------------------------------------------


@accounts_app.command("list")
def accounts_list() -> None:
    """Display the account pool."""
    pool = AccountPool()
    console.print(pool.status_table())


@accounts_app.command("add")
def accounts_add(
    token: str = typer.Argument(..., help="Account token to add"),
) -> None:
    """Add a new account token to the pool."""
    pool = AccountPool()
    acc = pool.add_account(token)
    console.print(f"[green]Added account[/green] [cyan]{acc.id}[/cyan]")


@accounts_app.command("remove")
def accounts_remove(
    account_id: str = typer.Argument(..., help="Account ID to remove"),
) -> None:
    """Remove an account from the pool by ID."""
    pool = AccountPool()
    try:
        pool.remove_account(account_id)
        console.print(f"[green]Removed account[/green] [cyan]{account_id}[/cyan]")
    except ValueError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(1)


@accounts_app.command("rotate")
def accounts_rotate() -> None:
    """Manually rotate to the next available account."""
    pool = AccountPool()
    new_acc = pool.rotate()
    if new_acc:
        console.print(f"[green]Rotated to account[/green] [cyan]{new_acc.id}[/cyan]")
    else:
        console.print("[red]No healthy accounts available to rotate to.[/red]")
        raise typer.Exit(1)


# ---------------------------------------------------------------------------
# ocu dashboard
# ---------------------------------------------------------------------------


@app.command()
def dashboard(
    port: int = typer.Option(DEFAULT_DASHBOARD_PORT, "--port", "-p", help="Dashboard port"),
) -> None:
    """Launch the web dashboard."""
    try:
        from opencode_unlimited.dashboard.server import create_app, run_dashboard
        from opencode_unlimited.proxy.proxy_chain import ProxyChain
    except ImportError as exc:
        console.print(f"[red]Import error:[/red] {exc}\nInstall extras: pip install opencode-unlimited[dashboard]")
        raise typer.Exit(1)

    cfg = load_config()
    proxy_chain = ProxyChain(cfg)
    account_pool = AccountPool()
    dash_app = create_app(proxy_chain, None, account_pool, cfg)

    console.print(Panel.fit(
        f"Dashboard running at [link]http://localhost:{port}[/link]\nPress [bold]Ctrl+C[/bold] to stop.",
        title="[cyan]ocu dashboard[/cyan]",
        border_style="cyan",
    ))
    try:
        run_dashboard(dash_app, port)
    except KeyboardInterrupt:
        console.print("\n[bold yellow]Dashboard stopped.[/bold yellow]")


# ---------------------------------------------------------------------------
# ocu tor
# ---------------------------------------------------------------------------


def _ensure_tor(cfg) -> None:
    """
    If the Tor lane is enabled but Tor isn't installed, offer to install it.
    Only prompts in an interactive terminal; otherwise the daemon simply runs
    without the Tor lane.
    """
    if not cfg.enable_tor:
        return
    from opencode_unlimited.egress.tor_installer import find_tor_binary

    if find_tor_binary() is not None:
        return
    if not sys.stdin.isatty():
        console.print("[dim]Tor not installed; continuing without the Tor lane.[/dim]")
        return
    console.print("[yellow]Tor is enabled but not installed.[/yellow]")
    if typer.confirm("Install Tor now?", default=True):
        if _install_tor_interactive(assume_yes=False, add_path=True):
            return
    console.print(
        "[dim]Continuing without the Tor lane. Run [bold]ocu tor install[/bold] later, "
        "or [bold]ocu lanes tor off[/bold] to stop this prompt.[/dim]"
    )


def _install_tor_interactive(*, assume_yes: bool, add_path: bool) -> bool:
    """Install Tor with the best method for this OS. Returns True if tor is usable afterwards."""
    import subprocess

    from opencode_unlimited.egress import tor_installer as ti

    options = ti.package_manager_options()
    if options:
        console.print("\n[bold cyan]Tor install options:[/bold cyan]")
        for i, (label, _) in enumerate(options, 1):
            console.print(f"  [bold]{i}.[/bold] {label}")
        bundle_idx = len(options) + 1
        console.print(f"  [bold]{bundle_idx}.[/bold] Official Tor Expert Bundle (no root, into {ti.INSTALL_DIR})")
        choice = "1" if assume_yes else typer.prompt("Select install method", default="1")
        try:
            idx = int(choice)
        except ValueError:
            idx = -1
        if 1 <= idx <= len(options):
            label, cmd = options[idx - 1]
            console.print(f"[cyan]Running:[/cyan] {' '.join(cmd)}")
            rc = subprocess.run(cmd).returncode
            if rc != 0:
                console.print(f"[red]Installer exited with code {rc}.[/red]")
                return False
            found = ti.find_tor_binary()
            if found:
                console.print(f"[green]Tor installed:[/green] {found}")
            return found is not None
        if idx != bundle_idx:
            console.print("[red]Invalid selection.[/red]")
            return False

    plat = ti.bundle_platform()
    if plat is None:
        console.print("[red]No official Tor bundle for this platform. Install Tor with your package manager.[/red]")
        return False
    if not assume_yes and not typer.confirm(
        f"Download the official Tor Expert Bundle ({plat}) from dist.torproject.org into {ti.INSTALL_DIR}?",
        default=True,
    ):
        return False

    from rich.progress import BarColumn, DownloadColumn, Progress, TransferSpeedColumn

    try:
        with Progress(
            "[progress.description]{task.description}", BarColumn(), DownloadColumn(),
            TransferSpeedColumn(), console=console, transient=True,
        ) as prog:
            task = prog.add_task("Downloading Tor", total=None)
            binary = ti.install_tor_bundle(
                progress=lambda done, total: prog.update(task, completed=done, total=total)
            )
    except Exception as exc:  # noqa: BLE001
        console.print(f"[red]Tor install failed:[/red] {exc}")
        return False

    version = ti.tor_version(str(binary)) or "unknown version"
    console.print(f"[green]Installed[/green] {version} at [cyan]{binary}[/cyan] (SHA-256 verified)")

    if add_path:
        _offer_add_to_path(binary.parent, assume_yes=assume_yes)
    return True


def _offer_add_to_path(directory: Path, *, assume_yes: bool) -> None:
    from opencode_unlimited.egress import tor_installer as ti

    if sys.platform != "win32":
        if not ti.path_contains(os.environ.get("PATH", ""), str(directory)):
            console.print(
                f"[dim]To use `tor` directly, add this to your shell profile:[/dim]\n"
                f'  export PATH="$PATH:{directory}"'
            )
        return
    if ti.user_path_has(directory):
        console.print(f"[dim]{directory} is already on your PATH.[/dim]")
        return
    if not assume_yes and not typer.confirm(f"Add {directory} to your user PATH?", default=True):
        console.print("[dim]Skipped. ocu still finds Tor there without PATH.[/dim]")
        return
    try:
        ti.add_to_user_path(directory)
    except Exception as exc:  # noqa: BLE001
        console.print(f"[red]Could not update PATH:[/red] {exc}")
        return
    console.print(
        f"[green]Added to user PATH:[/green] {directory}\n"
        "[dim]Open a new terminal for `tor` to be available there.[/dim]"
    )


@tor_app.command("status")
def tor_status() -> None:
    """Show whether Tor is installed, on PATH, and listening."""
    from opencode_unlimited.constants import TOR_SOCKS_PORT
    from opencode_unlimited.daemon import is_port_open
    from opencode_unlimited.egress import tor_installer as ti

    binary = ti.find_tor_binary()
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="dim")
    grid.add_column()
    grid.add_row("Installed:", "[green]yes[/green]" if binary else "[red]no[/red]  (run [bold]ocu tor install[/bold])")
    if binary:
        grid.add_row("Binary:", binary)
        grid.add_row("Version:", ti.tor_version(binary) or "[dim]unknown[/dim]")
        on_path = ti.user_path_has(Path(binary).parent)
        grid.add_row("On PATH:", "[green]yes[/green]" if on_path else "[yellow]no[/yellow]  (run [bold]ocu tor path[/bold])")
    listening = is_port_open("127.0.0.1", TOR_SOCKS_PORT)
    grid.add_row(f"SOCKS :{TOR_SOCKS_PORT}:", "[green]listening[/green]" if listening else "[dim]not listening[/dim]")
    grid.add_row("Tor lane:", "[green]on[/green]" if load_config().enable_tor else "[dim]off[/dim]")
    console.print(Panel(grid, title="[bold cyan]Tor[/bold cyan]", border_style="cyan"))


@tor_app.command("install")
def tor_install(
    yes: bool = typer.Option(False, "--yes", "-y", help="Don't ask for confirmation"),
    no_path: bool = typer.Option(False, "--no-path", help="Don't add Tor to PATH"),
    force: bool = typer.Option(False, "--force", help="Reinstall even if Tor is found"),
) -> None:
    """Install Tor (official bundle on Windows, package manager elsewhere) and add it to PATH."""
    from opencode_unlimited.egress import tor_installer as ti

    existing = ti.find_tor_binary()
    if existing and not force:
        console.print(f"[green]Tor is already installed:[/green] {existing}")
        if not no_path:
            _offer_add_to_path(Path(existing).parent, assume_yes=yes)
        return
    if not _install_tor_interactive(assume_yes=yes, add_path=not no_path):
        raise typer.Exit(1)


@tor_app.command("path")
def tor_path(
    yes: bool = typer.Option(False, "--yes", "-y", help="Don't ask for confirmation"),
) -> None:
    """Add the installed Tor's folder to your user PATH (Windows)."""
    from opencode_unlimited.egress import tor_installer as ti

    binary = ti.find_tor_binary()
    if binary is None:
        console.print("[red]Tor is not installed.[/red] Run [bold]ocu tor install[/bold].")
        raise typer.Exit(1)
    _offer_add_to_path(Path(binary).parent, assume_yes=yes)


@tor_app.command("renew")
def tor_renew() -> None:
    """Ask the running Tor for a new circuit (new exit IP)."""
    from opencode_unlimited.egress.tor_manager import TorManager

    tm = TorManager()
    if asyncio.run(tm.new_identity()):
        console.print("[green]New Tor identity requested.[/green]")
    else:
        console.print("[red]Could not reach the Tor control port. Is ocu running with Tor?[/red]")
        raise typer.Exit(1)


# ---------------------------------------------------------------------------
# ocu version
# ---------------------------------------------------------------------------


@app.command()
def version() -> None:
    """Show the installed version of opencode-unlimited."""
    console.print(f"opencode-unlimited [cyan]v{__version__}[/cyan]")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


if __name__ == "__main__":
    app()
