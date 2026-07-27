"""setup_status — structured setup progress for agent-driven onboarding.

Container-visible facts are computed live; host-only facts (doctor,
wizard position) are served from the snapshots the host UI persists
into the shared mount. A missing snapshot is null-plus-hint, not an
error: the host may simply never have run the UI yet.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

from app.deps import CallMeta, Deps, ProgressFn
from app.mcp.setup_status.schema import SetupStatusInput
from app.mcp.start_container.handler import _parse_services, _run_compose
from app.settings import REQUIRED_KEYS
from app.setup_journal import list_sessions, read_state

NAME = "setup_status"
DESCRIPTION = (
    "Report BetterAI setup progress: .env completeness, OpenRouter key "
    "presence, corpus/index state, per-service health, plus the host-side "
    "doctor snapshot and wizard position when available. Use this to "
    "decide which setup step to drive next via run_setup."
)


async def handle(
    input: SetupStatusInput,
    deps: Deps,
    meta: CallMeta,
    on_progress: ProgressFn | None = None,
) -> dict:
    root = Path(deps.settings.corpus_root)
    env_path = root / ".env"
    present = set()
    if env_path.exists():
        present = {
            line.split("=", 1)[0]
            for line in env_path.read_text(encoding="utf-8").splitlines()
            if "=" in line
        }
    key_path = root / "openrouter-key"
    key_exists = key_path.exists()

    try:
        index = await deps.pipeline.health()
    except Exception:  # noqa: BLE001 — status must not die with the index
        index = None

    listing = await asyncio.to_thread(
        _run_compose, deps.settings, ("ps", "--all", "--format", "json")
    )
    services = _parse_services(listing.stdout)

    return {
        "env": {
            "present": env_path.exists(),
            "missing": [key for key in REQUIRED_KEYS if key not in present],
        },
        "openrouter_key": {
            "present": key_exists,
            "non_empty": key_exists and bool(key_path.read_text(encoding="utf-8").strip()),
        },
        "corpus": {
            "rules": _count_markdown(root / "rules"),
            "skills": _count_markdown(root / "skills"),
        },
        "index": index,
        "services": services,
        "host": _host_snapshots(root),
    }


def _host_snapshots(root: Path) -> dict:
    doctor = None
    doctor_age_s = None
    doctor_path = root / "doctor-latest.json"
    if doctor_path.exists():
        try:
            doctor = json.loads(doctor_path.read_text(encoding="utf-8"))
            recorded = datetime.fromisoformat(str(doctor.get("ts")))
            doctor_age_s = int((datetime.now(UTC) - recorded).total_seconds())
        except (ValueError, TypeError):
            doctor = None

    wizard = None
    sessions = list_sessions(root)
    if sessions:
        wizard = read_state(root, sessions[0])

    snapshot: dict = {"doctor": doctor, "doctor_age_s": doctor_age_s, "wizard": wizard}
    if doctor is None:
        snapshot["hint"] = (
            "no host doctor snapshot; run `betterai setup` or open the UI on "
            "the host to produce one"
        )
    return snapshot


def _count_markdown(directory: Path) -> int:
    if not directory.is_dir():
        return 0
    return sum(1 for path in directory.rglob("*.md") if "_meta" not in path.parts)
