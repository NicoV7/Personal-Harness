"""Skill-source sync: pull each configured source into its own corpus
namespace, validate, land, reindex.

Sources come from settings.skill_sources (see app.settings.SkillSource): a
github repo (codeload tarball, ETag-cached) or a local directory. Each lands
under {corpus_root}/{rules,skills}/sources/<id>/ -- a replace-on-sync
namespace, so a file removed upstream disappears locally too, and the reader
ranks sources by their configured order (app/corpus/reader.py).

Stale-while-revalidate: the prompt hook calls ensure_fresh() every turn; it
never blocks or raises -- once a source's last attempt is older than the TTL
it schedules ONE background refresh for it and reports a one-line status. One
attempt per TTL window per source, failures recorded loudly (no retries).
"""

from __future__ import annotations

import asyncio
import io
import json
import shutil
import tarfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from app.corpus.reader import parse_artifact_text
from app.corpus.schema import Artifact
from app.errors import BetterAIError, Errors

if TYPE_CHECKING:
    from app.deps import Deps
    from app.settings import SkillSource

FETCH_TIMEOUT_SECONDS = 30.0
SOURCES_DIR = "sources"
MARKER_FILE = "skills-sync.json"
_ARTIFACT_TYPES = {"rules": "rule", "skills": "skill"}
_FILE_MODE = 0o640

# (artifact_dir, relative_path, raw_text, parsed_artifact)
Entry = tuple[str, str, str, Artifact]


def tarball_url(repo: str, ref: str) -> str:
    """Codeload archive URL for owner/repo at a branch or tag (the short
    /tar.gz/<ref> form accepts either)."""
    parts = repo.split("/")
    if len(parts) == 2 and all(parts) and ref:
        return f"https://codeload.github.com/{parts[0]}/{parts[1]}/tar.gz/{ref}"
    raise Errors.skills_sync_failed(repo, "expected 'owner/repo' and a non-empty ref")


def api_tarball_url(repo: str, ref: str) -> str:
    """Authenticated archive URL for owner/repo at a branch or tag. Codeload is
    anonymous-only, so a private source fetches through the REST API tarball
    endpoint (redirects to a signed codeload URL) with a bearer token."""
    parts = repo.split("/")
    if len(parts) == 2 and all(parts) and ref:
        return f"https://api.github.com/repos/{parts[0]}/{parts[1]}/tarball/{ref}"
    raise Errors.skills_sync_failed(repo, "expected 'owner/repo' and a non-empty ref")


class SkillsSync:
    """Per-process sync state; heavy collaborators arrive per call via Deps."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport
        self._state: dict[str, Any] | None = None
        self._state_loaded = False
        self._in_flight: set[str] = set()

    def ensure_fresh(self, deps: Deps) -> str | None:
        """One-line status for the prompt hook; schedules background refreshes
        for stale sources. Never blocks the serve path."""
        sources = deps.settings.skill_sources
        if not sources:
            return None
        state = self._load_state(deps)
        ttl = deps.settings.skills_sync_ttl
        lines: list[str] = []
        stale: list[SkillSource] = []
        for source in sources:
            if source.id in self._in_flight:
                lines.append(f"{source.id}: refreshing")
                continue
            entry = state.get(source.id) if state else None
            age = None if not entry else max(time.time() - float(entry.get("ts", 0)), 0.0)
            if age is not None and age < ttl:
                if entry.get("status") == "failed":
                    lines.append(f"{source.id}: FAILED [BAI-610] {entry.get('error')}")
                else:
                    lines.append(f"{source.id}: {_format_age(age)} ago")
            else:
                stale.append(source)
        for source in stale:
            self._in_flight.add(source.id)
        if stale:
            asyncio.get_running_loop().create_task(self._run_guarded(deps, tuple(stale)))
            lines.append("refreshing: " + ", ".join(source.id for source in stale))
        if not lines:
            return None
        return "BetterAI skills sync — " + " | ".join(lines)

    async def run_now(self, deps: Deps) -> dict:
        """Forcing entry point for `betterai sync` / POST /sync: syncs every
        source, reindexes if anything landed, then raises if any source failed
        (fail loud) -- but only after attempting them all, so a good source
        still lands when a sibling is broken."""
        sources = deps.settings.skill_sources
        if not sources:
            return {"status": "off", "written": 0, "sources": {}}
        results, failures = await self._sync_sources(deps, sources)
        if failures:
            raise Errors.skills_sync_failed(
                ", ".join(failures), "skill source(s) failed; see per-source status"
            )
        return {"status": "ok", "sources": results}

    async def _run_guarded(self, deps: Deps, sources: tuple[SkillSource, ...]) -> None:
        try:
            await self._sync_sources(deps, sources)
        except BetterAIError:
            pass  # per-source failures already recorded in state + audit
        finally:
            for source in sources:
                self._in_flight.discard(source.id)

    async def _sync_sources(
        self, deps: Deps, sources: tuple[SkillSource, ...]
    ) -> tuple[dict, list[str]]:
        results: dict[str, dict] = {}
        failures: list[str] = []
        wrote = False
        for source in sources:
            try:
                summary = await self._sync_one(deps, source)
            except BetterAIError as error:
                self._save_source_state(
                    deps, source.id, {"ts": time.time(), "status": "failed", "error": str(error)}
                )
                deps.audit.record(
                    "skills_sync", {"status": "failed", "source": source.id, "error": str(error)}
                )
                results[source.id] = {"status": "failed", "error": str(error)}
                failures.append(source.id)
                continue
            results[source.id] = summary
            wrote = wrote or bool(summary.get("written"))
        if wrote:
            await deps.pipeline.index_corpus(deps.corpus.read())
        deps.audit.record("skills_sync", {"sources": results})
        return results, failures

    async def _sync_one(self, deps: Deps, source: SkillSource) -> dict:
        if source.type == "local":
            return self._sync_local(deps, source)
        return await self._sync_github(deps, source)

    async def _sync_github(self, deps: Deps, source: SkillSource) -> dict:
        etag = (self._source_state(deps, source.id) or {}).get("etag")
        response = await self._fetch(source, etag, _read_token(deps.settings.skills_token_file))
        if response.status_code == 304:
            self._save_source_state(
                deps, source.id, {"ts": time.time(), "etag": etag, "status": "unchanged"}
            )
            return {"status": "unchanged", "written": 0}
        entries = _parse_archive(source.location, response.content)
        _guard_collisions(deps, source.id, entries)
        written = _land(deps, source.id, entries)
        self._save_source_state(
            deps,
            source.id,
            {
                "ts": time.time(),
                "etag": response.headers.get("etag"),
                "status": "ok",
                "written": written,
            },
        )
        return {"status": "ok", "written": written}

    def _sync_local(self, deps: Deps, source: SkillSource) -> dict:
        root = Path(source.location)
        if not root.is_dir():
            raise Errors.skills_sync_failed(source.location, "local source path is not a directory")
        entries = _read_local(source.location, root)
        _guard_collisions(deps, source.id, entries)
        written = _land(deps, source.id, entries)
        self._save_source_state(
            deps, source.id, {"ts": time.time(), "status": "ok", "written": written}
        )
        return {"status": "ok", "written": written}

    async def _fetch(
        self, source: SkillSource, etag: str | None, token: str = ""
    ) -> httpx.Response:
        # A token routes through the authenticated REST tarball (private repos);
        # without one the anonymous codeload path is unchanged.
        if token:
            target = api_tarball_url(source.location, source.ref or "")
        else:
            target = tarball_url(source.location, source.ref or "")
        headers = {"If-None-Match": etag} if etag else {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
            headers["Accept"] = "application/vnd.github+json"
        try:
            async with httpx.AsyncClient(
                follow_redirects=True,
                timeout=FETCH_TIMEOUT_SECONDS,
                transport=self._transport,
            ) as client:
                response = await client.get(target, headers=headers)
        except httpx.HTTPError as error:
            raise Errors.skills_sync_failed(target, str(error)) from error
        if response.status_code not in (200, 304):
            raise Errors.skills_sync_failed(target, f"HTTP {response.status_code}")
        return response

    def _source_state(self, deps: Deps, source_id: str) -> dict[str, Any] | None:
        state = self._load_state(deps)
        return state.get(source_id) if state else None

    def _load_state(self, deps: Deps) -> dict[str, Any] | None:
        if not self._state_loaded:
            self._state_loaded = True
            try:
                parsed = json.loads(_marker_path(deps).read_text(encoding="utf-8"))
                self._state = parsed if isinstance(parsed, dict) else None
            except (OSError, ValueError):
                self._state = None
        return self._state

    def _save_source_state(self, deps: Deps, source_id: str, entry: dict[str, Any]) -> None:
        state = dict(self._load_state(deps) or {})
        state[source_id] = entry
        self._state = state
        self._state_loaded = True
        marker = _marker_path(deps)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps(state), encoding="utf-8")


def _read_token(token_file: str) -> str:
    """The skills auth token, or "" for anonymous sync. A configured-but-absent
    file is treated as anonymous (not an error): a public-only install can name
    the container path without ever writing the secret."""
    if not token_file:
        return ""
    path = Path(token_file)
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8").strip()


def _marker_path(deps: Deps) -> Path:
    # _meta/ is pruned by CorpusReader walks, so the marker never parses.
    return Path(deps.settings.corpus_root) / "_meta" / MARKER_FILE


def _parse_archive(repo: str, content: bytes) -> list[Entry]:
    """Every rules/skills .md in the archive, each validated as an Artifact --
    one invalid file aborts the whole source, corpus untouched."""
    entries: list[Entry] = []
    try:
        with tarfile.open(fileobj=io.BytesIO(content), mode="r:gz") as tar:
            for member in tar.getmembers():
                if not member.isfile() or not member.name.endswith(".md"):
                    continue
                if any(part == ".." for part in Path(member.name).parts):
                    raise Errors.skills_sync_failed(repo, f"unsafe path {member.name!r}")
                parts = Path(member.name).parts[1:]  # drop the "<repo>-<ref>/" root
                if len(parts) < 2 or parts[0] not in _ARTIFACT_TYPES:
                    continue
                handle = tar.extractfile(member)
                if handle is None:
                    continue
                text = handle.read().decode("utf-8")
                rel = str(Path(*parts[1:]))
                artifact = _validated(repo, parts[0], rel, text)
                entries.append((parts[0], rel, text, artifact))
    except (tarfile.TarError, UnicodeDecodeError, OSError) as error:
        raise Errors.skills_sync_failed(repo, f"unreadable archive: {error}") from error
    return entries


def _read_local(label: str, root: Path) -> list[Entry]:
    """Every rules/skills .md under a local source dir, each validated."""
    entries: list[Entry] = []
    for artifact_dir in _ARTIFACT_TYPES:
        base = root / artifact_dir
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.md")):
            rel = str(path.relative_to(base))
            text = path.read_text(encoding="utf-8")
            artifact = _validated(label, artifact_dir, rel, text)
            entries.append((artifact_dir, rel, text, artifact))
    return entries


def _validated(label: str, artifact_dir: str, rel: str, text: str) -> Artifact:
    try:
        return parse_artifact_text(
            text,
            artifact_type=_ARTIFACT_TYPES[artifact_dir],
            scope="global",
            source_path=f"{label}:{artifact_dir}/{rel}",
        )
    except BetterAIError as error:
        raise Errors.skills_sync_failed(label, str(error)) from error


def _guard_collisions(deps: Deps, source_id: str, entries: list[Entry]) -> None:
    """Never clobber user-authored artifacts: a synced id already living
    outside a managed namespace (builtin/ or sources/) aborts this source.
    Cross-source id collisions are allowed -- the reader resolves them by
    configured precedence."""
    synced_ids = {artifact.id for _, _, _, artifact in entries}
    for existing in deps.corpus.read():
        if existing.id not in synced_ids:
            continue
        path = existing.source_path or ""
        managed = "/builtin/" in path or f"/{SOURCES_DIR}/" in path
        if not managed:
            raise Errors.skills_sync_failed(
                source_id,
                f"id {existing.id!r} already exists as a user-authored artifact; "
                "rename it upstream",
            )


def _land(deps: Deps, source_id: str, entries: list[Entry]) -> int:
    """Replace-on-sync into this source's dedicated namespace, so files
    removed upstream disappear locally too."""
    root = Path(deps.settings.corpus_root)
    for artifact_dir in _ARTIFACT_TYPES:
        target = root / artifact_dir / SOURCES_DIR / source_id
        if target.exists():
            shutil.rmtree(target)
    for artifact_dir, rel, text, _ in entries:
        path = root / artifact_dir / SOURCES_DIR / source_id / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        path.chmod(_FILE_MODE)
    return len(entries)


def _format_age(age: float) -> str:
    seconds = int(age)
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    return f"{seconds // 3600}h"
