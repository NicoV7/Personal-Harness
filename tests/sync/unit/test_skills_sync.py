"""SkillsSync: tarball landing, ETag short-circuit, guards, TTL gating.

Multi-source API: settings carry a tuple of SkillSource; each lands under its
own sources/<id>/ namespace and its own marker entry (app/sync/skills.py)."""

from __future__ import annotations

import asyncio
import io
import json
import tarfile
import time
from pathlib import Path

import httpx
import pytest

from app.errors import SkillsSyncError
from app.settings import SkillSource
from app.sync.skills import SkillsSync, api_tarball_url, tarball_url
from tests.mcp.gate_helpers import FakeCorpus, make_deps, make_settings, make_skill

REPO = "test/skills"

SKILL_MD = """---
id: synced-skill
title: Synced skill
category: testing
---

Use composition.
"""

INVALID_MD = "no frontmatter here"


def _source(source_id: str = "default", *, repo: str = REPO, ref: str = "main") -> SkillSource:
    return SkillSource(id=source_id, type="github", location=repo, ref=ref)


def _targz(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, text in files.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo(name=f"skills-main/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def _serving(content: bytes, headers: dict | None = None):
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, content=content, headers=headers or {})

    return httpx.MockTransport(handler), requests


def _sync_deps(tmp_path, *, transport, corpus=None, ttl=3600, sources=None):
    settings = make_settings(
        tmp_path, skill_sources=sources or (_source(),), skills_sync_ttl=ttl
    )
    return make_deps(
        tmp_path, settings=settings, corpus=corpus, sync=SkillsSync(transport=transport)
    )


def _write_marker(deps, state: dict) -> Path:
    marker = Path(deps.settings.corpus_root) / "_meta" / "skills-sync.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps(state), encoding="utf-8")
    return marker


def test_tarball_url_derivation():
    # arrange / act / assert: the short /tar.gz/<ref> form accepts a branch or tag
    assert tarball_url(REPO, "main") == "https://codeload.github.com/test/skills/tar.gz/main"
    with pytest.raises(SkillsSyncError):
        tarball_url("owner/repo/extra", "main")
    with pytest.raises(SkillsSyncError):
        tarball_url(REPO, "")


def test_api_tarball_url_derivation():
    # arrange / act / assert: the REST tarball endpoint carries owner/repo/ref
    assert (
        api_tarball_url(REPO, "main") == "https://api.github.com/repos/test/skills/tarball/main"
    )
    with pytest.raises(SkillsSyncError):
        api_tarball_url("owner/repo/extra", "main")
    with pytest.raises(SkillsSyncError):
        api_tarball_url(REPO, "")


async def test_run_now_uses_authenticated_tarball_when_token_present(tmp_path):
    # arrange: a token file makes the source private -> authenticated REST tarball
    transport, requests = _serving(_targz({"skills/testing/synced-skill.md": SKILL_MD}))
    token_file = tmp_path / "skills-token"
    token_file.write_text("ghp_secret\n", encoding="utf-8")
    settings = make_settings(
        tmp_path, skill_sources=(_source(),), skills_token_file=str(token_file)
    )
    deps = make_deps(tmp_path, settings=settings, sync=SkillsSync(transport=transport))

    # act
    await deps.sync.run_now(deps)

    # assert: hit api.github.com with a bearer header (token stripped of newline)
    assert len(requests) == 1
    assert str(requests[0].url) == "https://api.github.com/repos/test/skills/tarball/main"
    assert requests[0].headers.get("authorization") == "Bearer ghp_secret"
    assert requests[0].headers.get("accept") == "application/vnd.github+json"


async def test_run_now_stays_anonymous_without_token(tmp_path):
    # arrange: no token file configured (default) -> anonymous codeload, unchanged
    transport, requests = _serving(_targz({"skills/testing/synced-skill.md": SKILL_MD}))
    deps = _sync_deps(tmp_path, transport=transport)

    # act
    await deps.sync.run_now(deps)

    # assert
    assert len(requests) == 1
    assert str(requests[0].url) == "https://codeload.github.com/test/skills/tar.gz/main"
    assert requests[0].headers.get("authorization") is None


async def test_configured_token_file_absent_falls_back_to_anonymous(tmp_path):
    # arrange: the container path is named but the secret was never written
    transport, requests = _serving(_targz({"skills/testing/synced-skill.md": SKILL_MD}))
    settings = make_settings(
        tmp_path,
        skill_sources=(_source(),),
        skills_token_file=str(tmp_path / "missing-token"),
    )
    deps = make_deps(tmp_path, settings=settings, sync=SkillsSync(transport=transport))

    # act
    await deps.sync.run_now(deps)

    # assert: a missing file is anonymous, not an error
    assert str(requests[0].url) == "https://codeload.github.com/test/skills/tar.gz/main"
    assert requests[0].headers.get("authorization") is None


async def test_run_now_lands_files_and_stamps_marker(tmp_path):
    # arrange
    transport, _ = _serving(
        _targz({"skills/testing/synced-skill.md": SKILL_MD}), {"etag": '"v1"'}
    )
    deps = _sync_deps(tmp_path, transport=transport)

    # act
    summary = await deps.sync.run_now(deps)

    # assert
    landed = (
        Path(deps.settings.corpus_root)
        / "skills"
        / "sources"
        / "default"
        / "testing"
        / "synced-skill.md"
    )
    assert summary == {"status": "ok", "sources": {"default": {"status": "ok", "written": 1}}}
    assert landed.read_text(encoding="utf-8") == SKILL_MD
    marker = json.loads(
        (Path(deps.settings.corpus_root) / "_meta" / "skills-sync.json").read_text()
    )
    assert marker["default"]["status"] == "ok"
    assert marker["default"]["etag"] == '"v1"'


async def test_etag_304_short_circuits(tmp_path):
    # arrange
    sent: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request.headers.get("if-none-match"))
        return httpx.Response(304)

    deps = _sync_deps(tmp_path, transport=httpx.MockTransport(handler))
    _write_marker(deps, {"default": {"ts": 0, "etag": '"v1"', "status": "ok"}})

    # act
    summary = await deps.sync.run_now(deps)

    # assert
    assert sent == ['"v1"']
    assert summary["sources"]["default"]["status"] == "unchanged"


async def test_invalid_artifact_aborts_whole_source(tmp_path):
    # arrange
    transport, _ = _serving(
        _targz({"skills/good.md": SKILL_MD, "skills/bad.md": INVALID_MD})
    )
    deps = _sync_deps(tmp_path, transport=transport)

    # act / assert: nothing lands for this source, not even the valid file
    with pytest.raises(SkillsSyncError):
        await deps.sync.run_now(deps)
    assert not (Path(deps.settings.corpus_root) / "skills" / "sources" / "default").exists()


async def test_collision_with_user_artifact_aborts(tmp_path):
    # arrange
    transport, _ = _serving(_targz({"skills/synced-skill.md": SKILL_MD}))
    deps = _sync_deps(
        tmp_path, transport=transport, corpus=FakeCorpus([make_skill("synced-skill")])
    )

    # act / assert
    with pytest.raises(SkillsSyncError):
        await deps.sync.run_now(deps)


async def test_off_disables_run_now_and_status_line(tmp_path):
    # arrange: gate_helpers default settings have skill_sources=()
    deps = make_deps(tmp_path)

    # act / assert
    assert await deps.sync.run_now(deps) == {"status": "off", "written": 0, "sources": {}}
    assert deps.sync.ensure_fresh(deps) is None


async def test_ensure_fresh_within_ttl_reports_age_without_fetching(tmp_path):
    # arrange
    transport, requests = _serving(_targz({}))
    deps = _sync_deps(tmp_path, transport=transport)
    _write_marker(deps, {"default": {"ts": time.time() - 60, "etag": None, "status": "ok"}})

    # act
    line = deps.sync.ensure_fresh(deps)

    # assert
    assert "default:" in line and "ago" in line
    assert requests == []


async def test_ensure_fresh_stale_schedules_background_refresh(tmp_path):
    # arrange
    transport, requests = _serving(_targz({"skills/testing/synced-skill.md": SKILL_MD}))
    deps = _sync_deps(tmp_path, transport=transport, ttl=1)
    _write_marker(deps, {"default": {"ts": time.time() - 7200, "etag": None, "status": "ok"}})

    # act
    line = deps.sync.ensure_fresh(deps)
    for _ in range(50):
        if requests:
            break
        await asyncio.sleep(0.01)

    # assert
    assert "refreshing" in line
    assert requests


async def test_failure_is_recorded_and_reported_next_turn(tmp_path):
    # arrange
    deps = _sync_deps(
        tmp_path, transport=httpx.MockTransport(lambda request: httpx.Response(500))
    )

    # act
    with pytest.raises(SkillsSyncError):
        await deps.sync.run_now(deps)
    line = deps.sync.ensure_fresh(deps)

    # assert: one attempt per TTL window, loud status line meanwhile
    assert "FAILED [BAI-610]" in line
