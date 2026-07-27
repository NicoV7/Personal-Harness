"""Input schema for setup_status (no parameters)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class SetupStatusInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


INPUT_MODEL = SetupStatusInput
