"""Inspect repositories and sources without declaring them first.

`discover` answers two questions: what skills does this repository hold anywhere
in its tree, and what skillsets does this remote declaration publish? The same
repo-wide search also powers `add-source --all` and `install --fallback`, so the
content limits and symlink rules of the catalogue apply everywhere.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from fastmcp import Skill

from skillsets_mcp import catalog, declaration, git
from skillsets_mcp.cache import LockState, source_dir
from skillsets_mcp.config import load_config
from skillsets_mcp.errors import CatalogError, ConfigError, SyncError
from skillsets_mcp.sources import GitSource, LocalSource, SkillSource, is_selected
from skillsets_mcp.sync import ensure_cached


@dataclass(frozen=True)
class DiscoveredSkill:
    """One skill found in a source, with its path relative to the source root."""

    name: str
    description: str
    path: str


@dataclass(frozen=True)
class DiscoveredSkillset:
    """One skillset published by a remote declaration source."""

    name: str
    title: str
    description: str
    include: tuple[str, ...]
    skillsets: tuple[str, ...]


@dataclass(frozen=True)
class Discovery:
    """What one source offers; ``root`` is ``None`` when an optional source was skipped."""

    source: SkillSource
    root: Path | None
    skills: tuple[DiscoveredSkill, ...] = ()
    skillsets: tuple[DiscoveredSkillset, ...] = ()
    config_files: tuple[Path, ...] = ()
    skipped: tuple[tuple[str, str], ...] = ()


def discover_repo_skills(
    root: Path,
    *,
    source: SkillSource | None = None,
    cache_root: Path | None = None,
    base: Path | None = None,
) -> list[Skill]:
    """Load every skill of a repository, honouring source shaping and filters."""
    directories = search_skills(root, source=source)
    skills = catalog.load_skill_directories(root, directories, source=source, cache_root=cache_root, base=base)
    return catalog.filter_skills(skills, source) if source is not None else skills


def inspect_source(
    source: SkillSource,
    cache_root: Path,
    *,
    all_: bool = False,
    lock: LockState | None = None,
    offline: bool = False,
    base: Path | None = None,
) -> Discovery:
    """Inspect a parsed source and return its skills or skillsets."""
    if all_ and source.kind != "skills":
        raise ConfigError("--all only applies to skill sources")
    try:
        if source.kind == "skills":
            return _inspect_skills(source, cache_root, all_=all_, lock=lock, offline=offline, base=base)
        return _inspect_skillsets(source, cache_root, lock=lock, offline=offline, base=base)
    except (CatalogError, SyncError) as exc:
        if not source.optional:
            raise
        return Discovery(source=source, root=None, skipped=((source.locator, _skip_reason(source, exc)),))


def repo_sources(
    source: SkillSource,
    *,
    cache_root: Path,
    offline: bool = False,
    base: Path | None = None,
    cwd: Path | None = None,
) -> list[str]:
    """One source spec per skill directory found anywhere in a repository.

    Git locators point at the exact directory and commit, so each skill can be
    selected and pinned independently. Local locators are relative to ``base``
    (the configuration file that will declare them) when possible.
    """
    if source.kind != "skills":
        raise ConfigError("--all only applies to skill sources")
    if source.optional or source.omit or source.frontmatter or source.frontmatter_remove or source.patches:
        raise ConfigError("--all cannot be combined with --optional, --omit, --frontmatter, --frontmatter-remove or --patch")
    commit: str | None = None
    if isinstance(source, LocalSource):
        root = _local_path(source, cwd)
        if not root.is_dir():
            raise CatalogError(f"source {source.locator!r} does not exist: {root}")
    else:
        root = _git_checkout(source, cache_root, lock=None, offline=offline)
        try:
            commit = git.head(root)
        except git.GitError as exc:
            raise ConfigError(f"cannot read {source.locator!r}: {exc}") from exc
    directories = search_skills(root, source=source)
    loaded = catalog.load_skill_directories(root, directories, source=source)
    pairs = [directory for skill, directory in zip(loaded, directories, strict=True) if is_selected(skill.name, source.select, source.exclude)]
    if not pairs:
        if source.select or source.exclude:
            raise CatalogError(f"source {source.locator!r} matched no skills")
        raise CatalogError(f"source {source.locator!r} has no skills")
    if isinstance(source, LocalSource):
        return [_local_locator(directory, base) for directory in pairs]
    pinned = cast(str, commit)
    if source.backend and source.repo_path:
        base_locator = f"{source.backend}:{source.repo_path}"
        return [f"{base_locator}//{'' if _relative(directory, root) == '.' else _relative(directory, root)}@{pinned}" for directory in pairs]
    return [
        (f"{source.url}/tree/{pinned}/." if _relative(directory, root) == "." else f"{source.url}/tree/{pinned}/{_relative(directory, root)}")
        for directory in pairs
    ]


def _inspect_skills(
    source: SkillSource,
    cache_root: Path,
    *,
    all_: bool,
    lock: LockState | None,
    offline: bool,
    base: Path | None,
) -> Discovery:
    if all_:
        if isinstance(source, LocalSource):
            root = _local_path(source, base)
            if not root.is_dir():
                raise CatalogError(f"source {source.locator!r} does not exist: {root}")
        else:
            root = _git_checkout(source, cache_root, lock=lock, offline=offline)
        directories = search_skills(root, source=source)
    else:
        if isinstance(source, GitSource):
            _git_checkout(source, cache_root, lock=lock, offline=offline)
        root, reason = catalog.source_root(source, cache_root, base=base, lock=lock, offline=offline)
        if root is None:
            return Discovery(source=source, root=None, skipped=((source.locator, reason or ""),))
        directories = catalog._skill_directories(root, source)
    skills = catalog.load_skill_directories(root, directories, source=source, cache_root=cache_root, base=base)
    skills = catalog.filter_skills(skills, source)
    items = tuple(
        DiscoveredSkill(name=skill.name, description=skill.description, path=_relative(directory, root))
        for skill, directory in zip(skills, directories, strict=True)
    )
    return Discovery(source=source, root=root, skills=items)


def search_skills(root: Path, *, source: SkillSource | None = None) -> list[Path]:
    """Find every skill directory in ``root``, without the three-level depth cap.

    A skill at ``root`` itself is the only result. Otherwise dot-directories and
    symlinked directories are never entered, a directory containing ``SKILL.md``
    ends that branch (nested skills are not separate sources), and duplicate
    directory names are refused because they would make two skills share a name.
    """
    if (root / catalog.SKILL_FILE).is_file():
        catalog._validate_skill(root, root, source)
        return [root]
    found: list[Path] = []
    label = _label(source, root)
    entries = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        entries += len(dirnames) + len(filenames)
        if entries > catalog.MAX_SCAN_ENTRIES:
            raise CatalogError(f"{label} has more than {catalog.MAX_SCAN_ENTRIES} entries — limit {catalog.MAX_SCAN_ENTRIES} per source scan")
        base = Path(dirpath)
        dirnames[:] = sorted(name for name in dirnames if not name.startswith(".") and not (base / name).is_symlink())
        if catalog.SKILL_FILE in filenames:
            found.append(base)
            dirnames.clear()
    found.sort(key=lambda path: (len(path.relative_to(root).parts), str(path.relative_to(root)).lower()))
    by_name: dict[str, Path] = {}
    for directory in found:
        earlier = by_name.get(directory.name)
        if earlier is not None:
            first = _relative(earlier, root)
            second = _relative(directory, root)
            raise CatalogError(f"{label}: duplicate skill directory name {directory.name!r} at {first} and {second} — add each skill separately instead")
        by_name[directory.name] = directory
    for directory in found:
        catalog._validate_skill(directory, root, source)
    return found


def _inspect_skillsets(
    source: SkillSource,
    cache_root: Path,
    *,
    lock: LockState | None,
    offline: bool,
    base: Path | None,
) -> Discovery:
    if isinstance(source, LocalSource):
        checkout = _local_path(source, base)
        if not checkout.exists():
            if source.optional:
                return Discovery(source=source, root=None, skipped=((source.locator, f"does not exist: {checkout}"),))
            raise CatalogError(f"source {source.locator!r} does not exist: {checkout}")
    else:
        checkout = _git_checkout(source, cache_root, lock=lock, offline=offline)
    files = catalog._declaration_files(source, checkout)
    if not files:
        expected = ", ".join(declaration.SPELLINGS)
        raise CatalogError(f"source {source.locator!r} does not advertise a skillsets configuration — looked for {expected}")
    try:
        remote = load_config(files)
    except ConfigError as exc:
        raise CatalogError(f"source {source.locator!r}: {exc}") from exc
    selected = [name for name in sorted(remote.skillsets) if is_selected(name, source.select, source.exclude)]
    if not selected:
        raise CatalogError(f"source {source.locator!r} matched no skillsets")
    rows = tuple(
        DiscoveredSkillset(
            name=name,
            title=remote.skillsets[name].title,
            description=remote.skillsets[name].description,
            include=remote.skillsets[name].include,
            skillsets=tuple(item.name for item in catalog.expand_skillsets(remote.skillsets, [name])),
        )
        for name in selected
    )
    return Discovery(source=source, root=checkout, skillsets=rows, config_files=tuple(files))


def _git_checkout(
    source: GitSource,
    cache_root: Path,
    *,
    lock: LockState | None,
    offline: bool,
) -> Path:
    if lock is not None:
        problem = lock.problem(source, cache_root)
        if problem is not None:
            raise CatalogError(f"source {source.locator!r} {problem}")
    target = source_dir(cache_root, source)
    if (target / ".git").is_dir():
        return target
    if offline:
        raise CatalogError(f"offline: cache is missing {source.locator!r} — run skillsets-mcp sync when online")
    ensure_cached(source, target, lock_state=lock, offline=offline)
    return target


def _local_path(source: LocalSource, base: Path | None) -> Path:
    path = source.path.expanduser()
    if not path.is_absolute() and base is not None:
        path = base / path
    return path


def _local_locator(directory: Path, base: Path | None) -> str:
    anchor = (base if base is not None else Path.cwd()).resolve()
    try:
        relative = os.path.relpath(directory.resolve(), anchor)
    except ValueError:
        return directory.resolve().as_posix()
    posix = Path(relative).as_posix()
    if posix == "." or posix.startswith(".."):
        return posix
    return f"./{posix}"


def _relative(path: Path, root: Path) -> str:
    relative = path.relative_to(root).as_posix()
    return relative or "."


def _label(source: SkillSource | None, root: Path) -> str:
    return f"source {source.locator!r}" if source is not None else f"source {str(root)!r}"


def _skip_reason(source: SkillSource, exc: Exception) -> str:
    text = str(exc)
    prefix = f"source {source.locator!r} "
    return text[len(prefix) :] if text.startswith(prefix) else text
