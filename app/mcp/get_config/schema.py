"""Input schema for get_config (no parameters)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class GetConfigInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


INPUT_MODEL = GetConfigInput
