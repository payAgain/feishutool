"""Authentication manager — wraps lark-cli auth commands.

Handles:
- Reading lark-cli config
- Checking auth status (user vs bot)
- Device code OAuth login flow
- Token lifecycle management
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from lark_doc_dl.config import load_lark_cli_config, get_proxy_config, find_lark_cli

_LARK_CLI_CACHED: str | None = None


def _lark_cli() -> str:
    global _LARK_CLI_CACHED
    if _LARK_CLI_CACHED is None:
        _LARK_CLI_CACHED = os.environ.get("LARK_CLI") or find_lark_cli()
    return _LARK_CLI_CACHED


@dataclass
class AuthState:
    """Current authentication state."""

    app_id: str = ""
    identity: str = ""  # "user" | "bot" | ""
    user_name: str = ""
    user_open_id: str = ""
    logged_in: bool = False
    note: str = ""


@dataclass
class DeviceCodeResult:
    """Result from starting device code login."""

    device_code: str
    verification_url: str
    expires_in: int  # seconds


class AuthManager:
    """Manage Feishu authentication via lark-cli."""

    def __init__(self) -> None:
        self._config: dict | None = None
        self._state = AuthState()

    # ── Config ──────────────────────────────────────────────

    @property
    def config(self) -> dict:
        if self._config is None:
            self._config = load_lark_cli_config()
        return self._config

    @property
    def app_id(self) -> str:
        apps = self.config.get("apps", [])
        if not apps:
            return ""
        return apps[0].get("appId", "")

    # ── Auth Status ─────────────────────────────────────────

    def check_status(self) -> AuthState:
        """Run `lark-cli auth status` and parse the result."""
        env = self._build_env()
        try:
            result = subprocess.run(
                [_lark_cli(), "auth", "status"],
                capture_output=True, text=True,
                encoding="utf-8", errors="replace",
                timeout=15, env=env,
            )
            if result.returncode != 0:
                self._state = AuthState(note=result.stderr.strip())
                return self._state

            data = json.loads(result.stdout)
            identity = data.get("identity", "")
            self._state = AuthState(
                app_id=data.get("appId", self.app_id),
                identity=identity,
                user_name=data.get("userName", ""),
                user_open_id=data.get("userOpenId", ""),
                logged_in=(identity == "user"),
                note=data.get("note", ""),
            )
        except (subprocess.TimeoutExpired, json.JSONDecodeError, FileNotFoundError) as e:
            self._state = AuthState(note=f"Auth check failed: {e}")

        return self._state

    @property
    def is_authenticated(self) -> bool:
        return self._state.logged_in

    @property
    def is_bot_only(self) -> bool:
        return self._state.identity == "bot"

    # ── Device Code Login ───────────────────────────────────

    def start_login(self) -> DeviceCodeResult:
        """Start device code login flow.

        Returns DeviceCodeResult with verification_url for the user to open.
        """
        env = self._build_env()
        result = subprocess.run(
            [_lark_cli(), "auth", "login",
             "--domain", "all", "--recommend", "--no-wait"],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace",
            timeout=30, env=env,
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"Failed to start login: {result.stderr.strip()}"
            )

        # Parse JSON from stdout (may have proxy warning on stderr)
        output = result.stdout.strip()
        # Handle proxy warning prefix
        if output.startswith("["):
            # Find first JSON line
            for line in output.splitlines():
                if line.startswith("{"):
                    output = line
                    break

        data = json.loads(output)
        return DeviceCodeResult(
            device_code=data["device_code"],
            verification_url=data["verification_url"],
            expires_in=data.get("expires_in", 600),
        )

    def poll_login(
        self, device_code: str, *, timeout: int = 600,
        progress_callback=None,
    ) -> bool:
        """Poll for login completion.

        Args:
            device_code: From start_login().
            timeout: Max seconds to wait.
            progress_callback: Optional callable(elapsed, remaining).

        Returns:
            True if login successful.

        Raises:
            TimeoutError if user didn't authorize in time.
        """
        env = self._build_env()
        start = time.time()
        deadline = start + timeout

        # lark-cli will block until authorized or timeout — run with timeout
        while True:
            elapsed = int(time.time() - start)
            remaining = max(0, timeout - elapsed)
            if progress_callback:
                progress_callback(elapsed, remaining)

            if time.time() >= deadline:
                raise TimeoutError(
                    "Login timed out. Please try again."
                )

            try:
                result = subprocess.run(
                    [_lark_cli(), "auth", "login", "--device-code", device_code],
                    capture_output=True, text=True,
                    encoding="utf-8", errors="replace",
                    timeout=max(30, remaining), env=env,
                )
                if result.returncode == 0:
                    # Login successful — refresh state
                    self.check_status()
                    return self._state.logged_in

                # Check if still waiting
                output = (result.stdout + result.stderr).lower()
                if "authorization_pending" in output:
                    time.sleep(3)
                    continue
                if "expired_token" in output or "expired" in output:
                    raise TimeoutError("Device code expired. Please restart login.")
                if "access_denied" in output or "denied" in output:
                    raise PermissionError("User denied the authorization request.")

                # Unknown error — wait and retry
                time.sleep(3)

            except subprocess.TimeoutExpired:
                # lark-cli polling timed out — keep polling
                continue

        return False

    # ── Internal Helpers ────────────────────────────────────

    @staticmethod
    def _build_env() -> dict:
        """Build environment with proxy settings."""
        env = os.environ.copy()
        proxy = get_proxy_config()
        if proxy:
            # Let lark-cli handle its own proxy warning
            pass
        # User can set LARK_CLI_NO_PROXY=1 to bypass
        return env
