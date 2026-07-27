"""Host-side setup-wizard API under /api/local/setup/*.

Everything the container cannot do lives here: opening the browser,
writing the OpenRouter key, running the installer, compose up, and
harness wiring. The wizard page drives these endpoints directly; the
container-side setup tools reach them over host.docker.internal using
the heartbeat file `~/.betterai/ui/server.json`.

The pasted OpenRouter key terminates here: written 0600, never logged,
never audited with its value, never placed in the session journal.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import time
import uuid
import webbrowser
from dataclasses import asdict
from pathlib import Path

import httpx

from app.audit import AuditLog
from app.deps import CallMeta
from app.errors import BetterAIError, Errors
from app.installer.env_file import read_env, write_private
from app.installer.harness_ops import perform_harness
from app.installer.install_env import betterai_root
from app.setup_journal import (
    append_event,
    create_session,
    read_events,
    read_state,
    session_dir,
    write_state,
)

OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"
KEY_VALIDATE_TIMEOUT_S = 10.0
SSE_POLL_S = 0.25
SSE_KEEPALIVE_S = 15.0


def detect_setup(user_home: str) -> dict:
    """Auto-detection snapshot driving the wizard's step skipping.

    Side effect: persists doctor-latest.json so the container-side
    setup_status tool can serve host facts it cannot compute itself.
    """
    from app.doctor import failure_count, run_doctor

    root = Path(betterai_root(user_home))
    checks = run_doctor(user_home)
    payload = {
        "root_exists": root.is_dir(),
        "key_present": _check_ok(checks, "key-present"),
        "judge_model": _current_judge_model(root),
        "checks": [check.as_dict() for check in checks],
        "failures": failure_count(checks),
    }
    write_private(
        root / "doctor-latest.json",
        json.dumps({"ts": _now(), "checks": payload["checks"], "failures": payload["failures"]})
        + "\n",
    )
    return payload


def validate_openrouter_key(key: str, *, transport: httpx.BaseTransport | None = None) -> None:
    """One live probe against OpenRouter; 401/403 -> BAI-121, no retries."""
    try:
        with httpx.Client(transport=transport, timeout=KEY_VALIDATE_TIMEOUT_S) as client:
            response = client.get(
                OPENROUTER_MODELS_URL, headers={"Authorization": f"Bearer {key}"}
            )
    except httpx.HTTPError as exc:
        raise Errors.source_fetch_failed(OPENROUTER_MODELS_URL, str(exc)) from exc
    if response.status_code in (401, 403):
        raise Errors.config_invalid("openrouter_key", "key rejected by OpenRouter")
    if response.status_code >= 400:
        raise Errors.source_fetch_failed(OPENROUTER_MODELS_URL, f"HTTP {response.status_code}")


def setup_routes(user_home: str, *, key_transport: httpx.BaseTransport | None = None) -> list:
    from starlette.responses import JSONResponse, StreamingResponse
    from starlette.routing import Route

    root = Path(betterai_root(user_home))
    audit = AuditLog(str(root / "audit" / "audit.jsonl"))

    def ping(request) -> JSONResponse:
        return JSONResponse({"service": "betterai-ui"})

    def detect(request) -> JSONResponse:
        return JSONResponse(detect_setup(user_home))

    def session(request) -> JSONResponse:
        session_id = create_session(root)
        audit.record("setup_session_created", {"session_id": session_id}, _ui_meta())
        return JSONResponse({"session_id": session_id})

    async def events(request):
        session_id = request.path_params["session"]
        # On auto-reconnect the browser resends the last id it saw; honor it so
        # the stream resumes instead of replaying the whole journal (which
        # duplicated the agent chat). `?after=` stays as the explicit override.
        header_id = request.headers.get("last-event-id", "")
        after = int(header_id) if header_id.isdigit() else int(request.query_params.get("after", "0"))
        if not (session_dir(root, session_id) / "session.json").is_file():
            missing = Errors.setup_session_not_found(session_id)
            return JSONResponse(missing.envelope(), status_code=missing.http_status)

        async def stream():
            last_seq = after
            last_state_ts = None
            last_sent = time.monotonic()
            while True:
                for event in read_events(root, session_id, after_seq=last_seq):
                    last_seq = event["seq"]
                    last_sent = time.monotonic()
                    yield f"id: {event['seq']}\ndata: {json.dumps(event)}\n\n"
                state = read_state(root, session_id)
                if state and state.get("ts") != last_state_ts:
                    # The host writes state.json (single-writer rule), so step
                    # changes reach open tabs as synthetic frames, not journal lines.
                    last_state_ts = state.get("ts")
                    last_sent = time.monotonic()
                    frame = {"type": "step", "step": state.get("step"), "state": state}
                    yield f"data: {json.dumps(frame)}\n\n"
                if time.monotonic() - last_sent > SSE_KEEPALIVE_S:
                    last_sent = time.monotonic()
                    yield ": keepalive\n\n"
                await asyncio.sleep(SSE_POLL_S)

        return StreamingResponse(stream(), media_type="text/event-stream")

    async def state(request) -> JSONResponse:
        session_id = request.path_params["session"]
        body = await _json_body(request)
        try:
            written = write_state(
                root,
                session_id,
                step=str(body.get("step", "")),
                completed=list(body.get("completed", [])),
                answers=dict(body.get("answers") or {}),
            )
        except BetterAIError as exc:
            return JSONResponse(exc.envelope(), status_code=exc.http_status)
        audit.record("setup_step", {"session_id": session_id, "step": written["step"]}, _ui_meta())
        return JSONResponse({"state": written})

    async def open_wizard(request) -> JSONResponse:
        body = await _json_body(request)
        session_id = str(body.get("session_id", ""))
        if not (session_dir(root, session_id) / "session.json").is_file():
            missing = Errors.setup_session_not_found(session_id)
            return JSONResponse(missing.envelope(), status_code=missing.http_status)
        port = _heartbeat_port(root)
        url = f"http://127.0.0.1:{port}/#/setup/{session_id}"
        webbrowser.open(url)
        return JSONResponse({"opened": True, "url": url})

    async def key(request) -> JSONResponse:
        body = await _json_body(request)
        key_value = str(body.get("key", "")).strip()
        if not key_value:
            invalid = Errors.config_invalid("openrouter_key", "empty key")
            return JSONResponse(invalid.envelope(), status_code=invalid.http_status)
        try:
            await asyncio.to_thread(validate_openrouter_key, key_value, transport=key_transport)
        except BetterAIError as exc:
            return JSONResponse(exc.envelope(), status_code=exc.http_status)
        write_private(root / "openrouter-key", key_value + "\n")
        audit.record("setup_key_written", {}, _ui_meta())  # never the value
        return JSONResponse({"written": True})

    async def install(request) -> JSONResponse:
        from app.cli import perform_install

        body = await _json_body(request)
        judge_model = str(body.get("judge_model", "")).strip()
        if not judge_model:
            invalid = Errors.config_invalid("judge_model", "required")
            return JSONResponse(invalid.envelope(), status_code=invalid.http_status)
        key_path = root / "openrouter-key"
        if not key_path.is_file() or not key_path.read_text(encoding="utf-8").strip():
            invalid = Errors.config_invalid(
                "openrouter_key", "no key on disk; complete the openrouter_key step first"
            )
            return JSONResponse(invalid.envelope(), status_code=invalid.http_status)
        session_id = str(body.get("session_id", "")).strip()

        def on_step(message: str) -> None:
            # Stream install phases as journal `status` events so the wizard's
            # "installing…" button is not the only feedback for a slow step.
            if session_id and (session_dir(root, session_id) / "session.json").is_file():
                append_event(root, session_id, "status", text=message)

        try:
            # clients=[] on purpose: harness wiring is its own wizard step.
            installed_root = await asyncio.to_thread(
                perform_install,
                user_home,
                clients=[],
                granularity=str(body.get("granularity", "none")),
                memory_provider=str(body.get("memory_provider", "none")),
                judge_model=judge_model,
                openrouter_key_file=str(key_path),
                run_client_exec=False,
                prompt_improver_model=str(body.get("prompt_improver_model", "")),
                on_step=on_step,
            )
        except BetterAIError as exc:
            return JSONResponse(exc.envelope(), status_code=exc.http_status)
        audit.record("setup_install", {"judge_model": judge_model}, _ui_meta())
        return JSONResponse({"root": installed_root})

    def start(request) -> JSONResponse:
        from app.mcp_client import server_get

        compose_file = root / "docker-compose.yml"
        result = subprocess.run(
            ["docker", "compose", "-f", str(compose_file), "up", "-d", "--wait"],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            tail = (result.stderr or "").strip().splitlines()[-5:]
            detail = "; ".join(tail) if tail else "docker compose up -d --wait exited non-zero"
            failed = Errors.container_op_failed(detail)
            return JSONResponse(failed.envelope(), status_code=failed.http_status)
        audit.record("setup_start", {}, _ui_meta())
        try:
            return JSONResponse({"health": server_get(user_home, "/health")})
        except BetterAIError as exc:
            return JSONResponse(exc.envelope(), status_code=exc.http_status)

    async def harness(request) -> JSONResponse:
        body = await _json_body(request)
        clients = [str(name) for name in (body.get("clients") or ["claude", "codex"])]
        try:
            statuses = perform_harness(str(body.get("action", "")), clients, user_home)
        except BetterAIError as exc:
            return JSONResponse(exc.envelope(), status_code=exc.http_status)
        audit.record(
            "harness_toggle", {"action": body.get("action"), "clients": clients}, _ui_meta()
        )
        return JSONResponse({"clients": [asdict(status) for status in statuses]})

    return [
        Route("/api/local/ping", ping, methods=["GET"]),
        Route("/api/local/setup/detect", detect, methods=["GET"]),
        Route("/api/local/setup/session", session, methods=["POST"]),
        Route("/api/local/setup/open", open_wizard, methods=["POST"]),
        Route("/api/local/setup/key", key, methods=["POST"]),
        Route("/api/local/setup/install", install, methods=["POST"]),
        Route("/api/local/setup/start", start, methods=["POST"]),
        Route("/api/local/setup/harness", harness, methods=["POST"]),
        Route("/api/local/setup/{session}/events", events, methods=["GET"]),
        Route("/api/local/setup/{session}/state", state, methods=["POST"]),
    ]


def write_heartbeat(user_home: str, port: int) -> None:
    """Written by run_ui before serving; container tools read the port."""
    import os

    path = Path(betterai_root(user_home)) / "ui" / "server.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"port": port, "pid": os.getpid(), "ts": _now()}) + "\n")


def _heartbeat_port(root: Path) -> int:
    heartbeat = root / "ui" / "server.json"
    try:
        return int(json.loads(heartbeat.read_text(encoding="utf-8"))["port"])
    except (OSError, ValueError, KeyError) as exc:
        raise Errors.config_invalid("ui_heartbeat", f"unreadable {heartbeat}: {exc}") from exc


def _current_judge_model(root: Path) -> str | None:
    try:
        return read_env(root / ".env").get("BETTERAI_OPENROUTER_AGENT_MODEL") or None
    except BetterAIError:
        return None  # pre-install: the wizard's judge_model step is simply not done


def _check_ok(checks: list, check_id: str) -> bool:
    return any(check.id == check_id and check.ok for check in checks)


def _ui_meta() -> CallMeta:
    return CallMeta(
        agent_session_id=None,
        parent_agent_session_id=None,
        subagent_class="ui",
        tool_call_id=str(uuid.uuid4()),
    )


async def _json_body(request) -> dict:
    try:
        body = await request.json()
    except (ValueError, json.JSONDecodeError):
        raise Errors.config_invalid("body", "expected a JSON object") from None
    if not isinstance(body, dict):
        raise Errors.config_invalid("body", "expected a JSON object")
    return body


def _now() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat()
