"""Unit tests for the setup-wizard session journal."""

from __future__ import annotations

import json
import os

import pytest

from app.errors import ConfigInvalidError, SetupSessionNotFoundError
from app.setup_journal import (
    append_event,
    create_session,
    list_sessions,
    read_events,
    read_state,
    session_dir,
    write_state,
)


def test_create_session_writes_marker(tmp_path):
    session_id = create_session(tmp_path)

    marker = session_dir(tmp_path, session_id) / "session.json"
    payload = json.loads(marker.read_text(encoding="utf-8"))
    assert payload["session_id"] == session_id
    assert payload["created_ts"]


def test_append_assigns_monotonic_seq(tmp_path):
    session_id = create_session(tmp_path)

    first = append_event(tmp_path, session_id, "say", text="hello")
    second = append_event(tmp_path, session_id, "goto", step="openrouter_key")

    assert (first["seq"], second["seq"]) == (1, 2)
    assert second["step"] == "openrouter_key"


def test_read_events_replays_after_seq(tmp_path):
    session_id = create_session(tmp_path)
    for n in range(4):
        append_event(tmp_path, session_id, "say", text=f"msg {n}")

    tail = read_events(tmp_path, session_id, after_seq=2)

    assert [event["seq"] for event in tail] == [3, 4]
    assert tail[0]["text"] == "msg 2"


def test_read_events_skips_torn_line(tmp_path):
    session_id = create_session(tmp_path)
    append_event(tmp_path, session_id, "say", text="whole")
    events_path = session_dir(tmp_path, session_id) / "events.jsonl"
    with events_path.open("a", encoding="utf-8") as handle:
        handle.write('{"seq": 2, "type": "say", "te')  # torn concurrent write

    events = read_events(tmp_path, session_id)

    assert [event["seq"] for event in events] == [1]


def test_unknown_session_raises_bai_612(tmp_path):
    with pytest.raises(SetupSessionNotFoundError):
        append_event(tmp_path, "nope", "say", text="x")
    with pytest.raises(SetupSessionNotFoundError):
        read_events(tmp_path, "nope")


def test_prefill_whitelist_rejects_secret_like_fields(tmp_path):
    session_id = create_session(tmp_path)

    with pytest.raises(ConfigInvalidError):
        append_event(tmp_path, session_id, "prefill", fields={"openrouter_key": "sk-or-xxx"})

    accepted = append_event(tmp_path, session_id, "prefill", fields={"judge_model": "m"})
    assert accepted["fields"] == {"judge_model": "m"}


def test_bad_event_type_and_step_rejected(tmp_path):
    session_id = create_session(tmp_path)

    with pytest.raises(ConfigInvalidError):
        append_event(tmp_path, session_id, "shout", text="x")
    with pytest.raises(ConfigInvalidError):
        append_event(tmp_path, session_id, "goto", step="not-a-step")


def test_state_roundtrip_filters_unknown_answers(tmp_path):
    session_id = create_session(tmp_path)
    assert read_state(tmp_path, session_id) is None

    write_state(
        tmp_path,
        session_id,
        step="install",
        completed=["welcome", "bogus"],
        answers={"judge_model": "m", "openrouter_key": "sk-or-xxx"},
    )

    state = read_state(tmp_path, session_id)
    assert state["step"] == "install"
    assert state["completed"] == ["welcome"]
    assert state["answers"] == {"judge_model": "m"}  # secret-like key filtered


def test_list_sessions_newest_first(tmp_path):
    older = create_session(tmp_path)
    newer = create_session(tmp_path)
    marker = session_dir(tmp_path, newer) / "session.json"
    stat = (session_dir(tmp_path, older) / "session.json").stat()
    os.utime(marker, (stat.st_atime + 10, stat.st_mtime + 10))

    assert list_sessions(tmp_path)[0] == newer
