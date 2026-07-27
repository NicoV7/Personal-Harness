"""Input schema for harness_off."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class HarnessOffInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    clients: list[str] = ["claude", "codex"]


INPUT_MODEL = HarnessOffInput
