"""Harness wiring as one reusable operation, extracted from the CLI so
`betterai harness`, the setup wizard, and the harness_* MCP tools all run
the identical code path. Re-wiring stays `harness on`; install remains a
one-time step.
"""

from __future__ import annotations

from app.errors import Errors
from app.installer.adapters import (
    CLIENT_NAMES,
    ClientStatus,
    client_status,
    install_client,
    uninstall_client,
)
from app.installer.bridge import write_bridge
from app.installer.hooks_scripts import write_hook_scripts

HARNESS_ACTIONS = ("on", "off", "status")


def perform_harness(action: str, clients: list[str], user_home: str) -> list[ClientStatus]:
    if action not in HARNESS_ACTIONS:
        raise Errors.config_invalid("action", f"expected one of {HARNESS_ACTIONS}")
    unknown = sorted(set(clients) - set(CLIENT_NAMES))
    if unknown:
        raise Errors.config_invalid(
            "clients", f"unknown clients {unknown}; allowed: {list(CLIENT_NAMES)}"
        )
    if not clients:
        raise Errors.config_invalid("clients", "at least one client is required")
    if action == "on":
        write_hook_scripts(user_home)
        write_bridge(user_home)
    operations = {
        "on": lambda name: install_client(name, user_home),
        "off": lambda name: uninstall_client(name, user_home),
        "status": lambda name: client_status(name, user_home),
    }
    return [operations[action](name) for name in clients]
