"""CLI tests (config set, tor status). Config files go to a temp dir."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

import opencode_unlimited.cli as cli
import opencode_unlimited.config as config_mod


@pytest.fixture()
def tmp_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cfg_file = tmp_path / "config.toml"
    monkeypatch.setattr(config_mod, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config_mod, "CONFIG_FILE", cfg_file)
    return cfg_file


runner = CliRunner()


@pytest.mark.parametrize(
    "key,value,expected",
    [
        ("proxy_port", "9100", 9100),
        ("enable_tor", "off", False),
        ("log_level", "debug", "DEBUG"),
        ("lanes_priority", '["tor","direct"]', ["tor", "direct"]),
        ("lanes_priority", "warp, clean", ["warp", "clean"]),
    ],
)
def test_config_set(tmp_config: Path, key: str, value: str, expected: object) -> None:
    """Regression: config set used pydantic's model_fields and crashed with AttributeError."""
    result = runner.invoke(cli.app, ["config", "set", key, value])
    assert result.exit_code == 0, result.output
    assert getattr(config_mod.load_config(), key) == expected


def test_config_set_rejects_bad_value(tmp_config: Path) -> None:
    result = runner.invoke(cli.app, ["config", "set", "proxy_port", "70000"])
    assert result.exit_code == 1
    assert "Invalid value" in result.output


def test_config_set_unknown_key(tmp_config: Path) -> None:
    result = runner.invoke(cli.app, ["config", "set", "nope", "1"])
    assert result.exit_code == 1


def test_tor_status_runs(tmp_config: Path) -> None:
    result = runner.invoke(cli.app, ["tor", "status"])
    assert result.exit_code == 0, result.output
    assert "Installed" in result.output


class _Tty:
    def __init__(self, tty: bool) -> None:
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


def _cfg(enable_tor: bool = True):
    return config_mod.OCUConfig(enable_tor=enable_tor)


def test_ensure_tor_offers_install_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    from opencode_unlimited.egress import tor_installer as ti

    calls: list[dict] = []
    monkeypatch.setattr(ti, "find_tor_binary", lambda: None)
    monkeypatch.setattr(cli.sys, "stdin", _Tty(True))
    monkeypatch.setattr(cli.typer, "confirm", lambda *a, **k: True)
    monkeypatch.setattr(cli, "_install_tor_interactive", lambda **k: calls.append(k) or True)
    cli._ensure_tor(_cfg())
    assert calls == [{"assume_yes": False, "add_path": True}]


def test_ensure_tor_declined_continues(monkeypatch: pytest.MonkeyPatch) -> None:
    from opencode_unlimited.egress import tor_installer as ti

    monkeypatch.setattr(ti, "find_tor_binary", lambda: None)
    monkeypatch.setattr(cli.sys, "stdin", _Tty(True))
    monkeypatch.setattr(cli.typer, "confirm", lambda *a, **k: False)
    monkeypatch.setattr(cli, "_install_tor_interactive", lambda **k: pytest.fail("must not install"))
    cli._ensure_tor(_cfg())  # no exception, no install


@pytest.mark.parametrize("tty,enabled,installed", [(False, True, False), (True, False, False), (True, True, True)])
def test_ensure_tor_does_not_prompt(monkeypatch: pytest.MonkeyPatch, tty: bool, enabled: bool, installed: bool) -> None:
    """No prompt when non-interactive (background daemon), Tor lane off, or Tor already installed."""
    from opencode_unlimited.egress import tor_installer as ti

    monkeypatch.setattr(ti, "find_tor_binary", lambda: "C:/tor/tor.exe" if installed else None)
    monkeypatch.setattr(cli.sys, "stdin", _Tty(tty))
    monkeypatch.setattr(cli.typer, "confirm", lambda *a, **k: pytest.fail("must not prompt"))
    cli._ensure_tor(_cfg(enable_tor=enabled))