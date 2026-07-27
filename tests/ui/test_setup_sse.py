"""SSE streaming tests for the setup wizard event channel.

The stream is infinite, so both the portal-based TestClient (deadlocks
on close) and httpx.ASGITransport (buffers the whole body) are unusable;
these tests drive the route endpoint directly and consume the
StreamingResponse.body_iterator with a hard timeout.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from starlette.applications import Starlette
from starlette.requests import Request

from app.installer.install_env import betterai_root
from app.setup_journal import append_event, create_session, write_state
from app.ui.setup_api import setup_routes


@pytest.fixture()
def user_home(tmp_path) -> str:
    return str(tmp_path)


def events_endpoint(user_home: str):
    routes = setup_routes(user_home)
    return next(route for route in routes if route.path.endswith("/events")).endpoint


def make_request(session_id: str, *, after: int | None = None) -> Request:
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": f"/api/local/setup/{session_id}/events",
            "query_string": f"after={after}".encode() if after is not None else b"",
            "headers": [],
            "path_params": {"session": session_id},
        }
    )


async def read_frames(user_home: str, session_id: str, count: int, *, after: int | None = None):
    response = await events_endpoint(user_home)(make_request(session_id, after=after))
    assert response.media_type == "text/event-stream"
    frames: list[dict] = []
    try:
        async with asyncio.timeout(5):
            async for chunk in response.body_iterator:
                for line in str(chunk).splitlines():
                    if line.startswith("data: "):
                        frames.append(json.loads(line[len("data: ") :]))
                if len(frames) >= count:
                    break
    finally:
        await response.body_iterator.aclose()
    return frames


def make_request_with_last_event_id(session_id: str, last_event_id: str) -> Request:
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": f"/api/local/setup/{session_id}/events",
            "query_string": b"",
            "headers": [(b"last-event-id", last_event_id.encode())],
            "path_params": {"session": session_id},
        }
    )


async def read_raw(user_home: str, request: Request, min_data: int):
    response = await events_endpoint(user_home)(request)
    ids: list[int] = []
    data: list[dict] = []
    try:
        async with asyncio.timeout(5):
            async for chunk in response.body_iterator:
                for line in str(chunk).splitlines():
                    if line.startswith("id: "):
                        ids.append(int(line[len("id: ") :]))
                    if line.startswith("data: "):
                        data.append(json.loads(line[len("data: ") :]))
                if len(data) >= min_data:
                    break
    finally:
        await response.body_iterator.aclose()
    return ids, data


async def test_frames_carry_id_lines_for_reconnect(user_home):
    # Without `id:` lines the browser can't resume, so it replays and doubles
    # the chat. Each journal frame must be preceded by its seq as an SSE id.
    root = Path(betterai_root(user_home))
    session_id = create_session(root)
    for n in range(2):
        append_event(root, session_id, "say", text=f"m{n}")

    ids, _ = await read_raw(user_home, make_request(session_id), 2)

    assert ids[:2] == [1, 2]


async def test_last_event_id_header_resumes(user_home):
    root = Path(betterai_root(user_home))
    session_id = create_session(root)
    for n in range(3):
        append_event(root, session_id, "say", text=f"m{n}")

    _, data = await read_raw(user_home, make_request_with_last_event_id(session_id, "1"), 2)

    assert [frame["seq"] for frame in data[:2]] == [2, 3]


async def test_replay_from_seq(user_home):
    root = Path(betterai_root(user_home))
    session_id = create_session(root)
    for n in range(3):
        append_event(root, session_id, "say", text=f"msg {n}")

    frames = await read_frames(user_home, session_id, 2, after=1)

    assert [frame["seq"] for frame in frames] == [2, 3]
    assert frames[0]["text"] == "msg 1"


async def test_state_write_emits_step_frame(user_home):
    root = Path(betterai_root(user_home))
    session_id = create_session(root)
    append_event(root, session_id, "say", text="hello")
    write_state(root, session_id, step="openrouter_key", completed=["welcome"])

    frames = await read_frames(user_home, session_id, 2)

    assert frames[0]["type"] == "say"
    assert frames[1]["type"] == "step"
    assert frames[1]["step"] == "openrouter_key"
    assert frames[1]["state"]["completed"] == ["welcome"]


async def test_unknown_session_is_404_envelope(user_home):
    app = Starlette(routes=setup_routes(user_home))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/local/setup/unknown/events")
    assert response.status_code == 404
    assert response.json()["error"] == "BAI-612"
