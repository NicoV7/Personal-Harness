"""Setup-wizard session journal shared by the container MCP tools and the
host UI server.

The container appends agent events (say/prefill/goto) to
``<root>/setup/<session>/events.jsonl`` through the ``/data`` mount; the
host UI tails that file and streams it to the wizard page over SSE. The
host is the only writer of ``state.json`` (current wizard step); the
container reads it back through ``setup_status``. One writer per file —
no cross-boundary append races.

Secrets never enter the journal: ``PREFILL_FIELDS`` is a structural
whitelist and the OpenRouter key is not on it.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path

from app.errors import Errors

EVENT_TYPES = ("say", "prefill", "goto", "step", "status")

# The only wizard fields an agent may pre-fill. The OpenRouter key is
# deliberately absent: the user pastes it into the wizard directly.
PREFILL_FIELDS = (
    "judge_model",
    "prompt_improver_model",
    "granularity",
    "memory_provider",
    "clients",
    "read_gate",
    "receipt_gate",
    "comment_verbosity",
)

WIZARD_STEPS = (
    "welcome",
    "prereqs",
    "openrouter_key",
    "judge_model",
    "install",
    "start",
    "harness",
    "verify",
    "done",
)


def setup_root(data_root: str | Path) -> Path:
    return Path(data_root) / "setup"


def session_dir(data_root: str | Path, session_id: str) -> Path:
    return setup_root(data_root) / session_id


def create_session(data_root: str | Path) -> str:
    session_id = uuid.uuid4().hex
    directory = session_dir(data_root, session_id)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "session.json").write_text(
        json.dumps({"session_id": session_id, "created_ts": _now()}) + "\n",
        encoding="utf-8",
    )
    return session_id


def list_sessions(data_root: str | Path) -> list[str]:
    """Session ids, newest first by session.json mtime."""
    root = setup_root(data_root)
    if not root.is_dir():
        return []
    marked = [p for p in root.iterdir() if (p / "session.json").is_file()]
    marked.sort(key=lambda p: (p / "session.json").stat().st_mtime, reverse=True)
    return [p.name for p in marked]


def append_event(
    data_root: str | Path,
    session_id: str,
    event_type: str,
    *,
    text: str | None = None,
    fields: dict[str, str] | None = None,
    step: str | None = None,
) -> dict:
    """Append one journal line and return the event (with its seq)."""
    if event_type not in EVENT_TYPES:
        raise Errors.config_invalid("event_type", f"must be one of {EVENT_TYPES}")
    if fields is not None:
        unknown = sorted(set(fields) - set(PREFILL_FIELDS))
        if unknown:
            raise Errors.config_invalid(
                "prefill", f"fields not prefillable: {unknown}; allowed: {list(PREFILL_FIELDS)}"
            )
    if step is not None and step not in WIZARD_STEPS:
        raise Errors.config_invalid("step", f"must be one of {WIZARD_STEPS}")

    directory = _existing_session_dir(data_root, session_id)
    events_path = directory / "events.jsonl"
    event: dict = {"seq": _next_seq(events_path), "ts": _now(), "type": event_type}
    if text is not None:
        event["text"] = text
    if fields is not None:
        event["fields"] = fields
    if step is not None:
        event["step"] = step
    with events_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event) + "\n")
    return event


def read_events(data_root: str | Path, session_id: str, *, after_seq: int = 0) -> list[dict]:
    directory = _existing_session_dir(data_root, session_id)
    events_path = directory / "events.jsonl"
    if not events_path.exists():
        return []
    events = []
    for line in events_path.read_text(encoding="utf-8").splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue  # torn concurrent write of the final line; next read sees it whole
        if event.get("seq", 0) > after_seq:
            events.append(event)
    return events


def read_state(data_root: str | Path, session_id: str) -> dict | None:
    state_path = session_dir(data_root, session_id) / "state.json"
    if not state_path.exists():
        return None
    return json.loads(state_path.read_text(encoding="utf-8"))


def write_state(
    data_root: str | Path,
    session_id: str,
    *,
    step: str,
    completed: list[str],
    answers: dict[str, str] | None = None,
) -> dict:
    """Host-only writer: persist the wizard's position for setup_status."""
    if step not in WIZARD_STEPS:
        raise Errors.config_invalid("step", f"must be one of {WIZARD_STEPS}")
    directory = _existing_session_dir(data_root, session_id)
    state = {
        "step": step,
        "completed": [s for s in completed if s in WIZARD_STEPS],
        "answers": {k: v for k, v in (answers or {}).items() if k in PREFILL_FIELDS},
        "ts": _now(),
    }
    (directory / "state.json").write_text(json.dumps(state) + "\n", encoding="utf-8")
    return state


def _existing_session_dir(data_root: str | Path, session_id: str) -> Path:
    directory = session_dir(data_root, session_id)
    if not (directory / "session.json").is_file():
        raise Errors.setup_session_not_found(session_id)
    return directory


def _next_seq(events_path: Path) -> int:
    if not events_path.exists():
        return 1
    last = 0
    for line in events_path.read_text(encoding="utf-8").splitlines():
        try:
            last = max(last, int(json.loads(line).get("seq", 0)))
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
    return last + 1


def _now() -> str:
    return datetime.now(UTC).isoformat()
