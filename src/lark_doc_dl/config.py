"""Configuration management for lark-doc-dl."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

LARK_CLI_CONFIG_PATH = Path.home() / ".lark-cli" / "config.json"
LARK_DOC_CACHE_DIR = Path.home() / ".lark-doc-dl"


def find_lark_cli() -> str:
    """Find the lark-cli executable path.

    Returns:
        Full path to the lark-cli executable.

    Raises:
        RuntimeError if not found.
    """
    # 1. Check env var override
    env_path = os.environ.get("LARK_CLI")
    if env_path and shutil.which(env_path):
        return env_path

    # 2. Check common npm global locations
    candidates = [
        # npm global on Windows (cmd)
        Path.home() / "AppData" / "Roaming" / "npm" / "lark-cli.cmd",
        Path.home() / "AppData" / "Roaming" / "npm" / "lark-cli",
        # Global npm on Unix/macOS
        "/usr/local/bin/lark-cli",
        "/usr/bin/lark-cli",
    ]

    # 3. Use shutil.which
    which_path = shutil.which("lark-cli")
    if which_path:
        return which_path

    for c in candidates:
        if c.exists():
            return str(c)

    # 4. Try .cmd on Windows
    cmd_path = shutil.which("lark-cli.cmd")
    if cmd_path:
        return cmd_path

    raise RuntimeError(
        "lark-cli 未找到。请通过 npm 全局安装：\n"
        "    npm install -g @larksuite/cli"
    )


def load_lark_cli_config() -> dict[str, Any]:
    """Read lark-cli config to get appId and user info.

    Returns:
        Parsed config dict. Raises FileNotFoundError if not found.
    """
    if not LARK_CLI_CONFIG_PATH.exists():
        raise FileNotFoundError(
            f"lark-cli config not found at {LARK_CLI_CONFIG_PATH}. "
            "Please run `lark-cli config init` first."
        )
    with open(LARK_CLI_CONFIG_PATH, encoding="utf-8") as f:
        return json.load(f)


def get_proxy_config() -> str | None:
    """Return proxy URL from environment variables.

    Lark-specific bypass via LARK_CLI_NO_PROXY=1.
    """
    if os.environ.get("LARK_CLI_NO_PROXY") == "1":
        return None
    return os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")


def ensure_cache_dir() -> Path:
    """Ensure the local cache directory exists."""
    LARK_DOC_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    return LARK_DOC_CACHE_DIR
