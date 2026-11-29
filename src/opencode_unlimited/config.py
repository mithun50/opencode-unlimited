"""
config.py - Stdlib dataclass configuration model and TOML persistence for ocu.

Uses pure Python stdlib dataclasses (no pydantic/Rust extensions) so it
installs and runs cleanly on Termux (Android), Linux, macOS, and Windows.

Usage::

    from opencode_unlimited.config import load_config, save_config, reset_config

    cfg = load_config()
    cfg.proxy_port = 9000
    save_config(cfg)
"""

from __future__ import annotations

import logging
import sys
from dataclasses import asdict, dataclass, field
from typing import Any

from opencode_unlimited.constants import (
    CONFIG_DIR,
    CONFIG_FILE,
    DEFAULT_DASHBOARD_PORT,
    DEFAULT_PROXY_PORT,
    OPENCODE_API_HOST,
)

# ---------------------------------------------------------------------------
# tomllib / tomli import (stdlib in 3.11+, package on 3.10)
# ---------------------------------------------------------------------------

if sys.version_info >= (3, 11):
    import tomllib
else:
    try:
        import tomllib  # type: ignore[no-redef]
    except ModuleNotFoundError:
        import tomli as tomllib  # type: ignore[no-redef]

try:
    import tomli_w as _tomli_w

    def _dumps(data: dict[str, Any]) -> str:
        return _tomli_w.dumps(data)

except ModuleNotFoundError:  # pragma: no cover
    def _dumps(data: dict[str, Any]) -> str:  # type: ignore[misc]
        """Minimal TOML serialiser (no nested tables, strings + primitives only)."""
        lines: list[str] = []
        for key, value in data.items():
            if isinstance(value, bool):
                lines.append(f"{key} = {'true' if value else 'false'}")
            elif isinstance(value, (int, float)):
                lines.append(f"{key} = {value}")
            elif isinstance(value, str):
                escaped = value.replace("\\", "\\\\").replace('"', '\\"')
                lines.append(f'{key} = "{escaped}"')
            elif isinstance(value, list):
                items = ", ".join(
                    f'"{v}"' if isinstance(v, str) else str(v) for v in value
                )
                lines.append(f"{key} = [{items}]")
            else:
                lines.append(f'{key} = "{value}"')
        return "\n".join(lines) + "\n"


logger = logging.getLogger(__name__)

_VALID_LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
# Must match proxy_chain.LANE_ALIASES ("clean" is an alias of "clean_endpoint").
_VALID_LANES = {"direct", "clean", "clean_endpoint", "warp", "tor"}


def _validate_port(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        try:
            value = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{name} must be an integer, got {value!r}") from exc
    if value < 1 or value > 65535:
        raise ValueError(f"{name} must be between 1 and 65535, got {value}")
    return value


def _validate_bool(name: str, value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in {"true", "1", "yes", "on"}:
            return True
        if low in {"false", "0", "no", "off"}:
            return False
    raise ValueError(f"{name} must be a boolean, got {value!r}")


def _validate_log_level(value: Any) -> str:
    normalised = str(value).upper()
    if normalised not in _VALID_LOG_LEVELS:
        raise ValueError(
            f"log_level must be one of {sorted(_VALID_LOG_LEVELS)}, got {value!r}"
        )
    return normalised


def _validate_lanes(value: Any) -> list[str]:
    if not isinstance(value, list):
        raise TypeError("lanes_priority must be a list of strings")
    invalid = [lane for lane in value if str(lane).lower() not in _VALID_LANES]
    if invalid:
        raise ValueError(
            f"Unknown lane(s) in lanes_priority: {invalid}. "
            f"Valid values are: {sorted(_VALID_LANES)}"
        )
    return [str(lane).lower() for lane in value]


# ---------------------------------------------------------------------------
# Config model
# ---------------------------------------------------------------------------


@dataclass
class OCUConfig:
    """Runtime configuration for opencode-unlimited.

    All fields carry sensible defaults so the application starts correctly
    even without an existing config file.
    """

    proxy_port: int = DEFAULT_PROXY_PORT
    dashboard_port: int = DEFAULT_DASHBOARD_PORT
    enable_warp: bool = True
    enable_tor: bool = True
    enable_clean_endpoints: bool = True
    auto_resume: bool = True
    log_level: str = "INFO"
    lanes_priority: list[str] = field(default_factory=lambda: ["clean", "warp", "tor"])
    opencode_api_host: str = OPENCODE_API_HOST
    opencode_cli_path: str = ""
    opencode_desktop_path: str = ""

    def __setattr__(self, name: str, value: Any) -> None:
        if name in {"proxy_port", "dashboard_port"}:
            value = _validate_port(name, value)
        elif name in {"enable_warp", "enable_tor", "enable_clean_endpoints", "auto_resume"}:
            value = _validate_bool(name, value)
        elif name == "log_level":
            value = _validate_log_level(value)
        elif name == "lanes_priority":
            value = _validate_lanes(value)
        elif name in {"opencode_api_host", "opencode_cli_path", "opencode_desktop_path"}:
            value = str(value)
        super().__setattr__(name, value)

    def model_dump(self) -> dict[str, Any]:
        """Return a plain dict of all config fields."""
        return asdict(self)

    def as_toml_dict(self) -> dict[str, Any]:
        """Return a plain dict suitable for TOML serialisation."""
        return self.model_dump()


# ---------------------------------------------------------------------------
# Persistence helpers
# ---------------------------------------------------------------------------


def load_config() -> OCUConfig:
    """Load configuration from ``CONFIG_FILE``.

    If the file does not exist or is unreadable, returns a default
    ``OCUConfig`` instance. Partial configs are supported: missing keys
    fall back to their field defaults.
    """
    if not CONFIG_FILE.exists():
        logger.debug("Config file not found at %s, using defaults.", CONFIG_FILE)
        return OCUConfig()

    try:
        raw = CONFIG_FILE.read_bytes()
        data: dict[str, Any] = tomllib.loads(raw.decode("utf-8"))
        valid_keys = set(OCUConfig.__dataclass_fields__.keys())
        filtered = {k: v for k, v in data.items() if k in valid_keys}
        return OCUConfig(**filtered)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Failed to parse config file %s (%s). Falling back to defaults.",
            CONFIG_FILE,
            exc,
        )
        return OCUConfig()


def save_config(cfg: OCUConfig) -> None:
    """Persist *cfg* to ``CONFIG_FILE`` as TOML."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    toml_str = _dumps(cfg.as_toml_dict())
    CONFIG_FILE.write_text(toml_str, encoding="utf-8")
    logger.debug("Config saved to %s.", CONFIG_FILE)


def reset_config() -> OCUConfig:
    """Reset configuration to factory defaults."""
    default_cfg = OCUConfig()
    save_config(default_cfg)
    logger.info("Configuration reset to defaults at %s.", CONFIG_FILE)
    return default_cfg
