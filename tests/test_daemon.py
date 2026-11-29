"""Tests for background daemon startup checks and Tor process ownership."""

from __future__ import annotations

import os
import socket
from pathlib import Path

import pytest

import opencode_unlimited.daemon as daemon
from opencode_unlimited.egress.tor_manager import _build_torrc


class _FakeProc:
    def __init__(self, rc: int | None) -> None:
        self.pid = 4242
        self.returncode = rc

    def poll(self) -> int | None:
        return self.returncode


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture()
def tmp_dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(daemon, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(daemon, "LOG_FILE", tmp_path / "ocu.log")
    monkeypatch.setattr(daemon, "PID_FILE", tmp_path / "ocu.pid")
    return tmp_path


def test_spawn_reports_crash_instead_of_success(tmp_dirs: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression: a daemon that died at startup was reported as running."""
    monkeypatch.setattr(daemon.subprocess, "Popen", lambda *a, **k: _FakeProc(rc=1))
    with pytest.raises(RuntimeError, match="exited with code 1"):
        daemon.spawn_background_daemon(_free_port(), startup_timeout=5)


def test_spawn_times_out(tmp_dirs: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(daemon.subprocess, "Popen", lambda *a, **k: _FakeProc(rc=None))
    with pytest.raises(RuntimeError, match="did not open port"):
        daemon.spawn_background_daemon(_free_port(), startup_timeout=0.5)


def test_spawn_returns_pid_from_pid_file(tmp_dirs: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression: on Windows venvs Popen.pid is the launcher, not the daemon."""
    with socket.socket() as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen()
        port = srv.getsockname()[1]
        (tmp_dirs / "ocu.pid").write_text("9999")
        monkeypatch.setattr(daemon.subprocess, "Popen", lambda *a, **k: _FakeProc(rc=None))
        assert daemon.spawn_background_daemon(port, startup_timeout=5) == 9999


def test_torrc_ties_tor_to_this_process(tmp_path: Path) -> None:
    """Regression: tor.exe was orphaned after `ocu stop` on Windows."""
    torrc = _build_torrc(tmp_path, 9050, 9051)
    assert f"__OwningControllerProcess {os.getpid()}" in torrc
