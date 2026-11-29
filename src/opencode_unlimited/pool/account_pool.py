"""Account/session pool manager for opencode-unlimited."""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

from rich.table import Table
from rich.text import Text

from opencode_unlimited.constants import CONFIG_DIR

logger = logging.getLogger(__name__)

ACCOUNTS_FILE = CONFIG_DIR / "accounts.json"


@dataclass
class Account:
    """Represents a single OpenCode account/session token."""

    id: str
    token: str
    active: bool = False
    rate_limited: bool = False
    last_used: Optional[datetime] = None

    def masked_token(self) -> str:
        """Return token with middle chars masked."""
        if len(self.token) <= 8:
            return "****"
        return self.token[:4] + "*" * (len(self.token) - 8) + self.token[-4:]

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "token": self.token,
            "active": self.active,
            "rate_limited": self.rate_limited,
            "last_used": self.last_used.isoformat() if self.last_used else None,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Account":
        last_used = data.get("last_used")
        if last_used:
            last_used = datetime.fromisoformat(last_used)
        return cls(
            id=data["id"],
            token=data["token"],
            active=data.get("active", False),
            rate_limited=data.get("rate_limited", False),
            last_used=last_used,
        )


class AccountPool:
    """Manages a rotating pool of OpenCode accounts/tokens."""

    def __init__(self, config_path: Optional[Path] = None) -> None:
        self._accounts: list[Account] = []
        self._config_path = config_path or ACCOUNTS_FILE
        self._active_index: int = 0
        self.load()

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def load(self) -> None:
        """Load accounts from JSON file. Creates empty pool if file absent."""
        if not self._config_path.exists():
            logger.debug("No accounts file found at %s; starting empty pool.", self._config_path)
            self._accounts = []
            return
        try:
            raw = self._config_path.read_text(encoding="utf-8")
            data = json.loads(raw)
            self._accounts = [Account.from_dict(a) for a in data.get("accounts", [])]
            self._active_index = data.get("active_index", 0)
            # Clamp index to valid range
            if self._accounts:
                self._active_index = max(0, min(self._active_index, len(self._accounts) - 1))
            logger.info("Loaded %d accounts from %s", len(self._accounts), self._config_path)
        except (json.JSONDecodeError, KeyError, ValueError) as exc:
            logger.error("Failed to load accounts file: %s", exc)
            self._accounts = []

    def save(self) -> None:
        """Persist account pool to JSON file."""
        self._config_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "accounts": [a.to_dict() for a in self._accounts],
            "active_index": self._active_index,
        }
        self._config_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        logger.debug("Saved %d accounts to %s", len(self._accounts), self._config_path)

    # ------------------------------------------------------------------
    # Mutation
    # ------------------------------------------------------------------

    def add_account(self, token: str) -> Account:
        """Add a new account token to the pool."""
        account = Account(id=str(uuid.uuid4()), token=token)
        self._accounts.append(account)
        # Activate it if the pool was previously empty
        if len(self._accounts) == 1:
            account.active = True
            self._active_index = 0
        self.save()
        logger.info("Added account %s to pool", account.id)
        return account

    def remove_account(self, account_id: str) -> None:
        """Remove an account by ID."""
        before = len(self._accounts)
        self._accounts = [a for a in self._accounts if a.id != account_id]
        if len(self._accounts) == before:
            raise ValueError(f"Account {account_id!r} not found in pool")
        # Adjust active index
        if self._accounts:
            self._active_index = max(0, min(self._active_index, len(self._accounts) - 1))
            self._accounts[self._active_index].active = True
        else:
            self._active_index = 0
        self.save()
        logger.info("Removed account %s from pool", account_id)

    def mark_rate_limited(self, account_id: str) -> None:
        """Mark a specific account as rate-limited."""
        for acc in self._accounts:
            if acc.id == account_id:
                acc.rate_limited = True
                acc.active = False
                logger.warning("Account %s marked as rate-limited", account_id)
                self.save()
                return
        raise ValueError(f"Account {account_id!r} not found")

    def clear_rate_limits(self) -> None:
        """Reset rate_limited flag on all accounts."""
        for acc in self._accounts:
            acc.rate_limited = False
        self.save()
        logger.info("Cleared rate limits on all %d accounts", len(self._accounts))

    # ------------------------------------------------------------------
    # Selection
    # ------------------------------------------------------------------

    def get_active(self) -> Optional[Account]:
        """Return the current active, non-rate-limited account."""
        if not self._accounts:
            return None
        # Try current index first
        current = self._accounts[self._active_index]
        if not current.rate_limited:
            return current
        # Walk through pool for any healthy account
        for acc in self._accounts:
            if not acc.rate_limited:
                return acc
        return None

    def rotate(self) -> Optional[Account]:
        """Mark current account as rate-limited and switch to the next healthy one."""
        if not self._accounts:
            return None

        current = self._accounts[self._active_index]
        current.rate_limited = True
        current.active = False
        logger.warning("Rotating away from rate-limited account %s", current.id)

        # Find next non-rate-limited account
        total = len(self._accounts)
        for offset in range(1, total + 1):
            next_index = (self._active_index + offset) % total
            candidate = self._accounts[next_index]
            if not candidate.rate_limited:
                candidate.active = True
                candidate.last_used = datetime.utcnow()
                self._active_index = next_index
                self.save()
                logger.info("Rotated to account %s", candidate.id)
                return candidate

        # All accounts are rate-limited
        logger.error("All accounts are rate-limited - cannot rotate")
        self.save()
        return None

    # ------------------------------------------------------------------
    # Display
    # ------------------------------------------------------------------

    def status_table(self) -> Table:
        """Return a rich Table with the current pool status."""
        table = Table(title="Account Pool", show_lines=True)
        table.add_column("ID", style="dim", width=10)
        table.add_column("Token", style="cyan")
        table.add_column("Active", justify="center")
        table.add_column("Rate-Limited", justify="center")
        table.add_column("Last Used", style="dim")

        if not self._accounts:
            table.add_row("[dim]No accounts configured[/dim]", "", "", "", "")
            return table

        for acc in self._accounts:
            is_active = not acc.rate_limited and self._accounts.index(acc) == self._active_index
            active_str = Text("YES", style="bold green") if is_active else Text("no", style="dim")
            rl_str = Text("YES", style="bold red") if acc.rate_limited else Text("no", style="green")
            last_used = acc.last_used.strftime("%Y-%m-%d %H:%M:%S") if acc.last_used else "never"
            table.add_row(
                acc.id[:8] + "...",
                acc.masked_token(),
                active_str,
                rl_str,
                last_used,
            )

        return table

    def __len__(self) -> int:
        return len(self._accounts)

    def __repr__(self) -> str:
        return f"AccountPool(count={len(self._accounts)}, active_index={self._active_index})"
