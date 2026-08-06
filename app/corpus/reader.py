"""Corpus reader: markdown + YAML frontmatter -> validated Artifacts.

Validation lives in this one walk because retrieval, the read gate, and
edit_skill all consume the same Artifact model — a file that parses here
is indexable and servable everywhere. Invalid files fail loud (BAI-410)
instead of being skipped: a silently dropped rule is a harness lying
about its own corpus. Memories are the single lenient exception — they
are deprecated and parsed ONLY for `export-memories`.
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

import yaml
from pydantic import ValidationError

from app.corpus.schema import Artifact, Memory, Scope
from app.errors import ArtifactInvalidError, Errors

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?(.*)\Z", re.DOTALL)

# Directory name -> artifact type. The directory is authoritative over
# any `artifact_type` frontmatter key (the TS-era corpus files carry none).
_ARTIFACT_TYPE_DIRS = (("rules", "rule"), ("skills", "skill"))


class CorpusReader:
    """Walks the global root and (optionally) a repo root, stamping scope
    from which root a file lives under. On id collision the repo artifact
    replaces the global one (rules/_meta/conflict-resolution.md); the
    dropped global ids are echoed via overridden_global_ids()."""

    def __init__(
        self,
        global_root: str,
        repo_root: str | None = None,
        *,
        source_order: tuple[str, ...] = (),
    ) -> None:
        self.global_root = global_root
        self.repo_root = repo_root
        self.source_order = source_order
        self._overridden: list[str] | None = None
        self._parsed: dict[str, tuple[int, int, Artifact]] = {}

    def read(self) -> list[Artifact]:
        """Fresh walk on every call: the filesystem stays the system of
        record — a parse is reused only while its file's stat (mtime_ns,
        size) is unchanged, so edits and deletions appear next read."""
        walked: set[str] = set()
        global_artifacts = self._read_root(self.global_root, "global", walked)
        repo_artifacts = (
            self._read_root(self.repo_root, "repo", walked) if self.repo_root else []
        )
        for stale in set(self._parsed) - walked:
            del self._parsed[stale]
        merged, overridden = _merge_by_precedence(
            [*global_artifacts, *repo_artifacts], self.source_order
        )
        self._overridden = overridden
        return merged

    def _read_root(self, root: str, scope: Scope, walked: set[str]) -> list[Artifact]:
        artifacts: list[Artifact] = []
        for dir_name, artifact_type_name in _ARTIFACT_TYPE_DIRS:
            for path in _walk_markdown(Path(root) / dir_name):
                walked.add(str(path))
                artifacts.append(self._load_cached(path, artifact_type_name, scope))
        return artifacts

    def _load_cached(self, path: Path, artifact_type_name: str, scope: Scope) -> Artifact:
        # Only successful parses are cached: BAI-410 must re-raise per read.
        stat = path.stat()
        cached = self._parsed.get(str(path))
        if cached is not None and cached[:2] == (stat.st_mtime_ns, stat.st_size):
            return cached[2]
        artifact = _load_artifact(path, artifact_type_name, scope)
        self._parsed[str(path)] = (stat.st_mtime_ns, stat.st_size, artifact)
        return artifact

    def find(self, artifact_id: str) -> Artifact | None:
        for artifact in self.read():
            if artifact.id == artifact_id:
                return artifact
        return None

    def overridden_global_ids(self) -> list[str]:
        if self._overridden is None:
            self.read()
        return list(self._overridden or [])

    def read_memories(self) -> list[Memory]:
        """Deprecated memories, parsed ONLY for `export-memories`.
        Lenient by design (see schema.Memory): an export must not die on
        legacy field drift in files that are leaving the system."""
        roots: list[tuple[str, Scope]] = [(self.global_root, "global")]
        if self.repo_root:
            roots.append((self.repo_root, "repo"))
        memories: list[Memory] = []
        for root, scope in roots:
            memories.extend(_memories_under(Path(root) / "memories", scope))
        return memories


def _walk_markdown(directory: Path) -> list[Path]:
    """Every .md under `directory`, `_meta` trees pruned, sorted for a
    deterministic corpus order regardless of filesystem."""
    if not directory.is_dir():
        return []
    found: list[Path] = []
    for current, dir_names, file_names in os.walk(directory):
        dir_names[:] = sorted(name for name in dir_names if name != "_meta")
        found.extend(
            Path(current) / name for name in sorted(file_names) if name.endswith(".md")
        )
    return found


def _load_artifact(path: Path, artifact_type_name: str, scope: Scope) -> Artifact:
    return parse_artifact_text(
        path.read_text(encoding="utf-8"),
        artifact_type=artifact_type_name,
        scope=scope,
        source_path=str(path),
    )


def parse_artifact_text(
    raw: str, *, artifact_type: str, scope: Scope, source_path: str
) -> Artifact:
    """Full markdown text -> validated Artifact (shared with add_skill and
    configure_skill so there is exactly one frontmatter parser)."""
    frontmatter, body = split_frontmatter(source_path, raw)
    frontmatter.update(
        artifact_type=artifact_type,
        scope=scope,
        source_path=source_path,
        content_hash=hashlib.sha256(raw.encode("utf-8")).hexdigest(),
        body=body,
    )
    try:
        return Artifact(**frontmatter)
    except ValidationError as exc:
        raise Errors.artifact_invalid(source_path, _validation_summary(exc)) from exc


def split_frontmatter(source: str | Path, raw: str) -> tuple[dict, str]:
    """(frontmatter mapping, body) or BAI-410 naming `source`."""
    match = _FRONTMATTER_RE.match(raw)
    if match is None:
        raise Errors.artifact_invalid(str(source), "no frontmatter block found")
    try:
        data = yaml.safe_load(match.group(1))
    except yaml.YAMLError as exc:
        raise Errors.artifact_invalid(
            str(source), f"frontmatter is not valid YAML: {exc}"
        ) from exc
    if not isinstance(data, dict):
        raise Errors.artifact_invalid(str(source), "frontmatter is not a YAML mapping")
    return data, match.group(2)


def _validation_summary(exc: ValidationError) -> str:
    issues = (
        f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
        for error in exc.errors()
    )
    return f"frontmatter invalid: {'; '.join(issues)}"


def _precedence_rank(artifact: Artifact, source_order: tuple[str, ...]) -> int:
    """Corpus precedence (higher wins): builtin < each configured source in
    order < user-authored global < repo. Namespaces are read off source_path
    so the ranking survives a re-read from disk."""
    if artifact.scope == "repo":
        return len(source_order) + 2
    path = artifact.source_path or ""
    if "/builtin/" in path:
        return 0
    for index, source_id in enumerate(source_order):
        if f"/sources/{source_id}/" in path:
            return 1 + index
    if "/sources/" in path:
        # A landed source not in the configured order (config drift): rank it
        # just below user-authored files so a stale namespace never wins.
        return len(source_order)
    return len(source_order) + 1  # user-authored global


def _merge_by_precedence(
    artifacts: list[Artifact], source_order: tuple[str, ...]
) -> tuple[list[Artifact], list[str]]:
    """Dedup by id keeping the highest-precedence artifact; winners stay in
    first-seen order, and every id that lost a collision is reported."""
    best: dict[str, tuple[int, Artifact]] = {}
    overridden: list[str] = []
    for artifact in artifacts:
        rank = _precedence_rank(artifact, source_order)
        current = best.get(artifact.id)
        if current is None:
            best[artifact.id] = (rank, artifact)
        elif rank >= current[0]:
            best[artifact.id] = (rank, artifact)
            overridden.append(artifact.id)
        else:
            overridden.append(artifact.id)
    return [artifact for _, artifact in best.values()], overridden


def _memories_under(directory: Path, scope: Scope) -> list[Memory]:
    parsed = (_load_memory(path, scope) for path in _walk_markdown(directory))
    return [memory for memory in parsed if memory is not None]


def _load_memory(path: Path, scope: Scope) -> Memory | None:
    raw = path.read_text(encoding="utf-8")
    try:
        frontmatter, body = split_frontmatter(path, raw)
        return Memory(**{**frontmatter, "scope": scope, "source_path": str(path), "body": body})
    except (ArtifactInvalidError, ValidationError):
        return None
