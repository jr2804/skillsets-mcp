"""Materialise git sources in the cache."""

from __future__ import annotations

import shutil
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from skillsets_mcp import git
from skillsets_mcp.cache import LockEntry, source_dir, write_lock
from skillsets_mcp.errors import SyncError
from skillsets_mcp.sources import GitSource, SkillSource


@dataclass(frozen=True)
class SyncResult:
    """What one sync run resolved, skipped and recorded."""

    commits: Mapping[str, str]
    skipped: tuple[tuple[str, str], ...]
    lock: Path | None


def sync_sources(sources: Iterable[SkillSource], cache_root: Path) -> SyncResult:
    """Clone or update every git source; optional ones that fail are skipped."""
    grouped: dict[tuple[str, str], list[GitSource]] = {}
    for source in sources:
        if isinstance(source, GitSource):
            grouped.setdefault((source.url, source.ref or ""), []).append(source)
    commits: dict[str, str] = {}
    entries: dict[str, LockEntry] = {}
    skipped: list[tuple[str, str]] = []
    for group in grouped.values():
        primary = group[0]
        try:
            commit = materialise(primary, source_dir(cache_root, primary))
        except SyncError as exc:
            if any(not source.optional for source in group):
                raise
            skipped.extend((source.locator, str(exc)) for source in group)
            continue
        for source in group:
            commits[source.locator] = commit
            entries[source.locator] = LockEntry(url=source.url, ref=source.ref or "", commit=commit)
    lock = write_lock(cache_root, entries) if entries else None
    return SyncResult(commits=dict(commits), skipped=tuple(skipped), lock=lock)


def ensure_cached(source: GitSource, target: Path) -> None:
    """Clone ``source`` into ``target`` unless a checkout is already there.

    ``serve`` and ``catalog`` call this so a machine with an empty cache works
    without a manual ``sync``, while an existing checkout is never fetched or
    updated here: a synced machine starts with no network access. ``sync`` is
    what updates checkouts and records the commits in ``skills.lock.toml``.
    """
    if (target / ".git").is_dir():
        return
    materialise(source, target)


def materialise(source: GitSource, target: Path) -> str:
    """Clone or update one source and return the checked-out commit."""
    if target.exists() and not (target / ".git").is_dir():
        raise SyncError(f"cache entry {target} is not a git checkout — remove it")
    created = not (target / ".git").is_dir()
    try:
        if created:
            git.clone(source.url, target, ref=source.ref)
            return git.head(target)
        return git.update(target, ref=source.ref)
    except git.GitError as exc:
        if created:
            shutil.rmtree(target, ignore_errors=True)
            raise SyncError(f"cannot clone {source.url}: {exc}") from exc
        raise SyncError(f"cannot fetch {source.url}: {exc} (cache entry {target}; remove it and run sync again)") from exc
