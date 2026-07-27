"""Input schema for run_setup."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from app.setup_journal import PREFILL_FIELDS, WIZARD_STEPS


class RunSetupInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str | None = None
    say: str | None = None
    prefill: dict[str, str] | None = Field(
        default=None,
        description=(
            "Fill untouched wizard fields. Allowed keys: "
            f"{', '.join(PREFILL_FIELDS)}. Never pass secrets (the OpenRouter "
            "key is deliberately not prefillable)."
        ),
    )
    goto_step: str | None = Field(
        default=None,
        description="Navigate the wizard to a step.",
        json_schema_extra={"enum": list(WIZARD_STEPS)},
    )
    open_browser: bool = True


INPUT_MODEL = RunSetupInput
