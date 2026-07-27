"""_parse_clients validates --clients: a typo is a loud BAI-121, never a
silent default that wires the wrong client set (a swallowed `--clients
cluade` used to install claude+codex without telling anyone)."""

from __future__ import annotations

import pytest

from app.cli import _parse_clients
from app.errors import ConfigInvalidError


def test_known_clients_parse_and_strip_whitespace() -> None:
    assert _parse_clients("claude, codex ") == ["claude", "codex"]


def test_unknown_client_is_rejected_not_swallowed() -> None:
    with pytest.raises(ConfigInvalidError) as excinfo:
        _parse_clients("cluade")
    assert "cluade" in str(excinfo.value)


def test_empty_clients_is_rejected() -> None:
    with pytest.raises(ConfigInvalidError):
        _parse_clients("")
