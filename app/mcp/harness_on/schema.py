"""Input schema for harness_on."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class HarnessOnInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    clients: list[str] = ["claude", "codex"]


INPUT_MODEL = HarnessOnInput
