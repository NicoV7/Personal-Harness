"""Seed the engine's built-in corpus into the user's ~/.betterai.

The built-in meta-skills (how to author and operate BetterAI itself) ship
inside the wheel under ``app/builtin_corpus/{rules,skills}``. They are copied
into the corpus under a reserved ``builtin/`` namespace on every install so
they always track the running engine version -- engine-owned, replaced
wholesale on re-seed (this mirrors the replace-on-sync of SkillsSync, so a
built-in removed upstream disappears locally too). User-authored and sourced
artifacts sit at higher precedence and may override any built-in by id
(see app/corpus/reader.py).

The built-in corpus lives beside the code (not in the image's data volume)
because it is versioned with the engine; seeding is the one sanctioned copy
onto the host, run by `betterai install` before the container ever boots.
"""

from __future__ import annotations

import shutil
from importlib.resources import as_file, files
from pathlib import Path

BUILTIN_NAMESPACE = "builtin"
# The reader keys artifact type off the top-level dir name, so the built-in
# tree mirrors the corpus layout: builtin_corpus/{rules,skills}/...
_ARTIFACT_DIRS = ("rules", "skills")


def seed_builtin_corpus(corpus_root: str) -> int:
    """Replace ``<corpus_root>/{rules,skills}/builtin`` with the wheel's
    built-in corpus and return the number of files written.

    Idempotent: the ``builtin`` namespace is wiped and rewritten on every
    call, never merged, so a re-install always reflects exactly the built-in
    set of the installed engine.
    """
    root = Path(corpus_root)
    written = 0
    # files("app") / "builtin_corpus" addresses the data dir without requiring
    # it to be an importable package; as_file yields a real path even if the
    # distribution is zipped (uv/pip installs are unpacked, but stay robust).
    with as_file(files("app") / "builtin_corpus") as source_root:
        for artifact_dir in _ARTIFACT_DIRS:
            source = Path(source_root) / artifact_dir
            target = root / artifact_dir / BUILTIN_NAMESPACE
            if target.exists():
                shutil.rmtree(target)
            if not source.is_dir():
                continue
            shutil.copytree(source, target)
            written += sum(1 for path in target.rglob("*") if path.is_file())
    return written
