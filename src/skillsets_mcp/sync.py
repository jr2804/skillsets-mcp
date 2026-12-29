"""Materialise git sources in the cache."""

from __future__ import annotations

import shutil
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from skillsets_mcp import git
from skillsets_mcp.cache import (
    LockEntry,
    LockState,
    content_checksum,
    protect_checkout,
    read_lock,
    resolve_lock,
    source_dir,
    thaw_checkout,
    write_lock,
)
from skillsets_mcp.errors import SyncError
from skillsets_mcp.sources import GitSource, SkillSource


@dataclass(frozen=True)
class SyncResult:
    """What one sync run resolved, skipped and recorded."""

    commits: Mapping[str, str]
    skipped: tuple[tuple[str, str], ...]
    lock: Path | None


def sync_sources(
    sources: Iterable[SkillSource],
    cache_root: Path,
    *,
    lock_path: Path | None = None,
    frozen: bool = False,
    locked: bool = False,
    offline: bool = False,
) -> SyncResult:
    """Clone or update every git source; optional ones that fail are skipped."""
    grouped: dict[tuple[str, str], list[GitSource]] = {}
    for source in sources:
        if isinstance(source, GitSource):
            grouped.setdefault((source.url, source.ref or ""), []).append(source)
    selected_lock = resolve_lock(cache_root, lock_path)
    existing = read_lock(cache_root, path=selected_lock) if (locked or frozen) else {}
    state = LockState(entries=existing, locked=True, path=selected_lock)
    commits: dict[str, str] = {}
    entries: dict[str, LockEntry] = {}
    skipped: list[tuple[str, str]] = []
    for group in grouped.values():
        primary = group[0]
        if offline:
            offline_entries = _offline_entries(group, cache_root, skipped=skipped)
            for source, entry in offline_entries:
                commits[source.locator] = entry.commit
                entries[source.locator] = entry
            continue
        if locked:
            locked_entries = _locked_entries(group, existing, state, cache_root, selected_lock, skipped=skipped)
            for source, entry in locked_entries:
                commits[source.locator] = entry.commit
                entries[source.locator] = entry
            continue
        if frozen:
            frozen_entries = _frozen_entries(group, existing, selected_lock, cache_root, skipped=skipped)
            for source, entry in frozen_entries:
                commits[source.locator] = entry.commit
                entries[source.locator] = entry
            continue
        try:
            target = source_dir(cache_root, primary)
            commit = materialise(primary, target)
            checksum = content_checksum(target)
        except (SyncError, OSError) as exc:
            if isinstance(exc, SyncError) and any(not source.optional for source in group):
                raise
            if isinstance(exc, OSError):
                raise SyncError(f"cannot checksum {source_dir(cache_root, primary)}: {exc}") from exc
            skipped.extend((source.locator, str(exc)) for source in group)
            continue
        for source in group:
            commits[source.locator] = commit
            entries[source.locator] = LockEntry(url=source.url, ref=source.ref or "", commit=commit, checksum=checksum)
    if offline:
        return SyncResult(commits=dict(commits), skipped=tuple(skipped), lock=None)
    if locked or frozen:
        return SyncResult(commits=dict(commits), skipped=tuple(skipped), lock=selected_lock if selected_lock.exists() else None)
    lock = write_lock(cache_root, entries, path=selected_lock) if entries else None
    derived = cache_root / "derived"
    if derived.exists():
        shutil.rmtree(derived, ignore_errors=True)
    return SyncResult(commits=dict(commits), skipped=tuple(skipped), lock=lock)


def _offline_entries(
    group: list[GitSource],
    cache_root: Path,
    *,
    skipped: list[tuple[str, str]],
) -> list[tuple[GitSource, LockEntry]]:
    found: list[tuple[GitSource, LockEntry]] = []
    for source in group:
        target = source_dir(cache_root, source)
        if not (target / ".git").is_dir():
            message = f"offline: cache is missing {source.locator!r} — run skillsets-mcp sync when online"
            if source.optional:
                skipped.append((source.locator, message))
                continue
            raise SyncError(message)
        try:
            commit = git.head(target)
            checksum = content_checksum(target)
        except (git.GitError, OSError) as exc:
            raise SyncError(f"cannot read {target}: {exc}") from exc
        found.append((source, LockEntry(url=source.url, ref=source.ref or "", commit=commit, checksum=checksum)))
    return found


def _locked_entries(
    group: list[GitSource],
    existing: Mapping[str, LockEntry],
    state: LockState,
    cache_root: Path,
    lock_path: Path,
    *,
    skipped: list[tuple[str, str]],
) -> list[tuple[GitSource, LockEntry]]:
    found: list[tuple[GitSource, LockEntry]] = []
    for source in group:
        entry = existing.get(source.locator)
        if entry is None:
            if source.optional:
                skipped.append((source.locator, f"is not in {lock_path}"))
                continue
            raise SyncError(f"source {source.locator!r} is not in the lock file {lock_path} — run skillsets-mcp sync")
        problem = state.problem(source, cache_root)
        if problem is not None:
            raise SyncError(f"source {source.locator!r} {problem}")
        found.append((source, entry))
    return found


def _frozen_entries(
    group: list[GitSource],
    existing: Mapping[str, LockEntry],
    lock_path: Path,
    cache_root: Path,
    *,
    skipped: list[tuple[str, str]],
) -> list[tuple[GitSource, LockEntry]]:
    found: list[tuple[GitSource, LockEntry]] = []
    for source in group:
        entry = existing.get(source.locator)
        if entry is None:
            if source.optional:
                skipped.append((source.locator, f"is not in {lock_path}"))
                continue
            raise SyncError(f"source {source.locator!r} is not in the lock file {lock_path} — run skillsets-mcp sync")
        if entry.url != source.url or entry.ref != (source.ref or ""):
            raise SyncError(f"source {source.locator!r} does not match its lock file entry — run skillsets-mcp sync")
        target = source_dir(cache_root, source)
        _checkout_at(source, target, entry.commit)
        try:
            checksum = content_checksum(target)
        except OSError as exc:
            raise SyncError(f"cannot checksum {target}: {exc}") from exc
        if entry.checksum is None:
            raise SyncError(f"lock file {lock_path} has no checksum for source {source.locator!r} — run skillsets-mcp sync to update it")
        if checksum != entry.checksum:
            raise SyncError(
                f"source {source.locator!r} does not match the checksum in {lock_path} — "
                "the source or lock file changed; run skillsets-mcp sync to update the lock"
            )
        found.append((source, entry))
    return found


def ensure_cached(source: GitSource, target: Path, *, lock_state: LockState | None = None, offline: bool = False) -> None:
    """Clone ``source`` into ``target`` unless a checkout is already there.

    ``serve`` and ``catalog`` call this so a machine with an empty cache works
    without a manual ``sync``, while an existing checkout is never fetched or
    updated here: a synced machine starts with no network access. ``sync`` is
    what updates checkouts and records the commits in ``skills.lock.toml``.
    In locked mode a missing checkout is not cloned; resolution reports the
    missing cache entry instead. A non-locked cold cache with a lock file clones
    the locked commit rather than the current tip. Offline mode never clones.
    """
    if (target / ".git").is_dir():
        return
    if lock_state is not None and lock_state.locked:
        return
    if offline:
        raise SyncError(f"offline: cache is missing {source.locator!r} — run skillsets-mcp sync when online")
    entry = lock_state.entries.get(source.locator) if lock_state is not None else None
    if entry is not None:
        _clone_at(source, target, entry.commit)
        return
    materialise(source, target)


def _checkout_at(source: GitSource, target: Path, commit: str) -> str:
    if target.exists() and not (target / ".git").is_dir():
        raise SyncError(f"cache entry {target} is not a git checkout — remove it")
    if not (target / ".git").is_dir():
        _clone_at(source, target, commit)
        return commit
    try:
        if git.head(target) == commit:
            return commit
        thaw_checkout(target)
        updated = git.update(target, ref=commit)
    except git.GitError as exc:
        raise SyncError(f"cannot fetch {source.url}: {exc} (cache entry {target}; remove it and run sync again)") from exc
    protect_checkout(target)
    return updated


def _clone_at(source: GitSource, target: Path, commit: str) -> None:
    if target.exists() and not (target / ".git").is_dir():
        raise SyncError(f"cache entry {target} is not a git checkout — remove it")
    try:
        git.clone(source.url, target, ref=commit)
    except git.GitError as exc:
        shutil.rmtree(target, ignore_errors=True)
        raise SyncError(f"cannot clone {source.url}: {exc}") from exc
    protect_checkout(target)


def materialise(source: GitSource, target: Path) -> str:
    """Clone or update one source and return the checked-out commit."""
    if target.exists() and not (target / ".git").is_dir():
        raise SyncError(f"cache entry {target} is not a git checkout — remove it")
    created = not (target / ".git").is_dir()
    try:
        if created:
            git.clone(source.url, target, ref=source.ref)
            commit = git.head(target)
        else:
            thaw_checkout(target)
            commit = git.update(target, ref=source.ref)
    except git.GitError as exc:
        if created:
            shutil.rmtree(target, ignore_errors=True)
            raise SyncError(f"cannot clone {source.url}: {exc}") from exc
        raise SyncError(f"cannot fetch {source.url}: {exc} (cache entry {target}; remove it and run sync again)") from exc
    protect_checkout(target)
    return commit
