"""Private-file and `.env` read/write helpers, extracted from app/cli.py
so the host setup API and container-side config tools can share them
without importing the CLI entrypoint. `.env` rewrites always back up the
previous file first — install and set_config never clobber.
"""

from __future__ import annotations

import shutil
import time
from pathlib import Path

from app.errors import Errors


def write_private(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(0o600)


def write_env(root: Path, values: dict[str, str]) -> None:
    env_path = root / ".env"
    if env_path.exists():
        shutil.copy2(env_path, root / f".env.bak.{int(time.time())}")
    write_private(env_path, "".join(f"{key}={value}\n" for key, value in values.items()))


def read_env(env_path: Path) -> dict[str, str]:
    """Parse KEY=VALUE lines; malformed lines are skipped, later keys win."""
    if not env_path.exists():
        raise Errors.config_invalid(
            "env_file", f"no .env at {env_path}; run `betterai install` first"
        )
    values: dict[str, str] = {}
    for line in env_path.read_text(encoding="utf-8").splitlines():
        key, separator, value = line.partition("=")
        if separator and key and not key.startswith("#"):
            values[key.strip()] = value.strip()
    return values
