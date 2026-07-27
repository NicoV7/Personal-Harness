"""run_setup — open and drive the setup wizard from an agent session.

The journal lives on the shared mount, so say/prefill/goto events are
durable even when the host UI is down; the UI replays them when the
wizard opens. Browser-open is a host action proxied through the host UI
server; when that is unreachable the result carries launch_command
instead of raising — a designed response shape, because "UI not running
yet" is the normal cold-start state, not a failure.
"""

from __future__ import annotations

from pathlib import Path

from app.deps import CallMeta, Deps, ProgressFn
from app.errors import Errors, UiUnreachableError
from app.mcp.host_ui import heartbeat_port, host_ui_post
from app.mcp.run_setup.schema import RunSetupInput
from app.setup_journal import append_event, create_session, read_state, session_dir

NAME = "run_setup"
DESCRIPTION = (
    "Open or drive the BetterAI setup wizard in the user's browser. Omit "
    "session_id to create a new session. `say` streams markdown into the "
    "wizard's chat panel; `prefill` pre-fills wizard form fields "
    "(whitelisted non-secret fields only — NEVER pass API keys or secrets; "
    "the user pastes the OpenRouter key into the wizard themselves); "
    "`goto_step` navigates the wizard. If the result has ui_running=false, "
    "the local UI is not up: run the returned launch_command (`betterai "
    "setup --session <id>`) on the host to open the wizard, then continue "
    "with this tool."
)


async def handle(
    input: RunSetupInput,
    deps: Deps,
    meta: CallMeta,
    on_progress: ProgressFn | None = None,
) -> dict:
    root = Path(deps.settings.corpus_root)
    if input.session_id is None:
        session_id = create_session(root)
        deps.audit.record("setup_session_created", {"session_id": session_id}, meta)
    else:
        session_id = input.session_id
        if not (session_dir(root, session_id) / "session.json").is_file():
            raise Errors.setup_session_not_found(session_id)

    appended: list[int] = []
    if input.say is not None:
        appended.append(append_event(root, session_id, "say", text=input.say)["seq"])
    if input.prefill is not None:
        appended.append(append_event(root, session_id, "prefill", fields=input.prefill)["seq"])
    if input.goto_step is not None:
        appended.append(append_event(root, session_id, "goto", step=input.goto_step)["seq"])
    if appended:
        deps.audit.record(
            "setup_message", {"session_id": session_id, "seqs": appended}, meta
        )

    launch_command = f"betterai setup --session {session_id}"
    ui_running = True
    url: str | None = None
    if input.open_browser:
        try:
            opened = await host_ui_post(
                root,
                "/api/local/setup/open",
                {"session_id": session_id},
                fallback_command=launch_command,
            )
            url = opened.get("url")
        except UiUnreachableError:
            ui_running = False
    else:
        port = heartbeat_port(root)
        ui_running = port is not None
        if port is not None:
            url = f"http://127.0.0.1:{port}/#/setup/{session_id}"

    result: dict = {
        "session_id": session_id,
        "url": url,
        "ui_running": ui_running,
        "wizard_state": read_state(root, session_id),
        "appended": appended,
    }
    if not ui_running:
        result["launch_command"] = launch_command
    return result
