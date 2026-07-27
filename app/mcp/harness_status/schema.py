"""Input schema for harness_status."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class HarnessStatusInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Same default as harness_on/off so status inspects exactly what "on" wires.
    clients: list[str] = ["claude", "codex"]


INPUT_MODEL = HarnessStatusInput
