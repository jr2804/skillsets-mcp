"""Materialise git sources in the cache."""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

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
        if not isinstance(source, GitSource):
            continue
        grouped.setdefault((source.url, source.ref or ""), []).append(source)
    commits: dict[str, str] = {}
    entries: dict[str, LockEntry] = {}
    skipped: list[tuple[str, str]] = []
    for group in grouped.values():
        primary = group[0]
        subdirs = None if any(source.subdir is None for source in group) else tuple(sorted({source.subdir for source in group if source.subdir is not None}))
        try:
            commit = materialise(primary, source_dir(cache_root, primary), subdirs=subdirs)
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


def materialise(source: GitSource, target: Path, *, subdirs: Sequence[str] | None = None) -> str:
    """Clone or update one source and return the checked-out commit."""
    if target.exists() and not (target / ".git").is_dir():
        raise SyncError(f"cache entry {target} is not a git checkout — remove it")
    if not (target / ".git").is_dir():
        target.parent.mkdir(parents=True, exist_ok=True)
        _git("clone", "--filter=blob:none", "--no-checkout", source.url, str(target))
    _set_sparse(target, subdirs)
    _git("-C", str(target), "fetch", "--prune", "--filter=blob:none", "origin", source.ref or "HEAD")
    _git("-C", str(target), "reset", "--hard", "FETCH_HEAD")
    return _git("-C", str(target), "rev-parse", "HEAD").strip()


def _set_sparse(target: Path, subdirs: Sequence[str] | None) -> None:
    sparse = target / ".git" / "info" / "sparse-checkout"
    if subdirs:
        current = _git("-C", str(target), "sparse-checkout", "list").split() if sparse.exists() else ()
        _git("-C", str(target), "sparse-checkout", "set", "--cone", *dict.fromkeys((*current, *subdirs)))
    elif sparse.exists():
        _git("-C", str(target), "sparse-checkout", "disable")


def _git(*args: str) -> str:
    cmd = (shutil.which("git") or "git", *args)
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except FileNotFoundError as exc:
        raise SyncError("git is not installed or not on PATH") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        last = detail.splitlines()[-1] if detail else f"exit code {result.returncode}"
        raise SyncError(f"{' '.join(cmd)} failed: {last}")
    return result.stdout
