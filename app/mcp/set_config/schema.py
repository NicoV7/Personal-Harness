"""Input schema for set_config."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class SetConfigInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    values: dict[str, str]


INPUT_MODEL = SetConfigInput
