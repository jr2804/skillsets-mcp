"""Resolve the sources of the served skillset into the skills it offers."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from fastmcp import Skill

from skillsets_mcp import declaration, git
from skillsets_mcp.cache import LockState, source_dir
from skillsets_mcp.config import Config, Skillset, load_config
from skillsets_mcp.errors import CatalogError, ConfigError, SkillsetsError
from skillsets_mcp.shaping import shape_skills
from skillsets_mcp.sources import (
    GitSource,
    LocalSource,
    SkillSource,
    conventional_root,
    has_shaping,
    is_selected,
)

SKILL_FILE = "SKILL.md"
MAX_DEPTH = 3
MAX_SCAN_ENTRIES = 1024
MAX_SKILL_ENTRIES = 1024
MAX_SKILL_FILE_BYTES = 1024 * 1024
MAX_SKILL_BYTES = 5 * 1024 * 1024
_MISSING_GIT = "is not synced — run skillsets-mcp sync"


@dataclass(frozen=True)
class SourceReport:
    """What one source produced, or why an optional source was skipped."""

    skillset: str
    source: SkillSource
    root: Path | None
    skills: tuple[Skill, ...] = ()
    directories: tuple[Path, ...] = ()
    skipped: str | None = None


@dataclass(frozen=True)
class Resolution:
    """A skillset's sources and the skills they resolve to."""

    skillset: Skillset
    sources: tuple[SourceReport, ...]
    skills: tuple[Skill, ...]


def resolve_skillset(
    config: Config,
    cache_root: Path,
    name: str | None = None,
    *,
    lock: LockState | None = None,
    offline: bool = False,
) -> Resolution:
    """Resolve the skillset to serve (``name`` or the default), in expansion order."""
    skillset = config.select(name)
    reports: list[SourceReport] = []
    for included in expand_skillsets(config.skillsets, [skillset.name]):
        reports.extend(_resolve_sources(included, cache_root, stack=(), lock=lock, offline=offline))
    merged = merge_reports(reports)
    if not merged:
        hint = " — run skillsets-mcp sync" if any(isinstance(report.source, GitSource) for report in reports) else ""
        raise CatalogError(f"skillset {skillset.name!r} resolved to 0 skills{hint}")
    return Resolution(skillset=skillset, sources=tuple(reports), skills=tuple(merged.values()))


def resolve_sources(
    skillset: Skillset,
    cache_root: Path,
    *,
    lock: LockState | None = None,
    offline: bool = False,
) -> list[SourceReport]:
    """Resolve the sources one skillset declares itself, in declaration order."""
    return _resolve_sources(skillset, cache_root, stack=(), lock=lock, offline=offline)


def declaration_files(source: SkillSource, cache_root: Path, *, base: Path | None = None) -> tuple[Path, ...]:
    """The declaration files a ``kind = "skillsets"`` source points at, when readable."""
    if isinstance(source, LocalSource):
        path = source.path.expanduser()
        if not path.is_absolute() and base is not None:
            path = base / path
        if not path.exists():
            return ()
        return _declaration_files(source, path)
    checkout = source_dir(cache_root, source)
    if not (checkout / ".git").is_dir():
        return ()
    return _declaration_files(source, checkout)


def merge_reports(reports: Sequence[SourceReport]) -> dict[str, Skill]:
    """Merge skills by name; a name provided twice is an error, not a shadow."""
    merged: dict[str, Skill] = {}
    origins: dict[str, str] = {}
    for report in reports:
        for skill in report.skills:
            kept = origins.get(skill.name)
            if kept is not None:
                if kept == report.source.locator:
                    raise CatalogError(f"skill {skill.name!r} is provided twice by {kept}")
                raise CatalogError(f"skill {skill.name!r} is provided by both {kept} and {report.source.locator}")
            merged[skill.name] = skill
            origins[skill.name] = report.source.locator
    return merged


def filter_skills(skills: Sequence[Skill], source: SkillSource) -> list[Skill]:
    """Apply a source's ``select`` and ``exclude`` patterns to the discovered skill names."""
    selected = [skill for skill in skills if is_selected(skill.name, source.select, source.exclude)]
    if not selected and (source.select or source.exclude):
        _no_match(source)
    return selected


def discover_skills(
    root: Path,
    *,
    source: SkillSource | None = None,
    cache_root: Path | None = None,
    base: Path | None = None,
) -> list[Skill]:
    """The skills of one source: the root itself, or a container scanned up to three levels."""
    return load_skill_directories(root, _skill_directories(root, source), source=source, cache_root=cache_root, base=base)


def load_skill_directories(
    root: Path,
    directories: Sequence[Path],
    *,
    source: SkillSource | None = None,
    cache_root: Path | None = None,
    base: Path | None = None,
) -> list[Skill]:
    """Validate and load skill directories found below ``root``, honouring source shaping."""
    return [skill for skill, _ in load_skill_entries(root, directories, source=source, cache_root=cache_root, base=base)]


def expand_skillsets(skillsets: Mapping[str, Skillset], names: Sequence[str]) -> list[Skillset]:
    """Expand includes: included skillsets first, then the skillset, each once."""
    expanded: list[Skillset] = []
    seen: set[str] = set()

    def visit(name: str) -> None:
        if name in seen:
            return
        seen.add(name)
        skillset = skillsets[name]
        for child in skillset.include:
            visit(child)
        expanded.append(skillset)

    for name in names:
        visit(name)
    return expanded


def _resolve_sources(
    skillset: Skillset,
    cache_root: Path,
    *,
    stack: tuple[str, ...],
    lock: LockState | None = None,
    offline: bool = False,
) -> list[SourceReport]:
    reports: list[SourceReport] = []
    for source in skillset.sources:
        if source.kind == "skillsets":
            try:
                reports.extend(_resolve_skillset_source(skillset, source, cache_root, stack=stack, lock=lock, offline=offline))
            except SkillsetsError as exc:
                if not source.optional:
                    raise
                reports.append(SourceReport(skillset=skillset.name, source=source, root=None, skipped=str(exc)))
            continue
        try:
            root, reason = source_root(source, cache_root, base=skillset.base, lock=lock, offline=offline)
            if root is None:
                reports.append(SourceReport(skillset=skillset.name, source=source, root=None, skipped=reason))
                continue
            entries = filter_skill_entries(
                discover_skill_entries(root, source=source, cache_root=cache_root, base=skillset.base),
                source,
            )
        except CatalogError as exc:
            if not source.optional:
                raise
            reports.append(SourceReport(skillset=skillset.name, source=source, root=root, skipped=str(exc)))
            continue
        reports.append(
            SourceReport(
                skillset=skillset.name,
                source=source,
                root=root,
                skills=tuple(skill for skill, _ in entries),
                directories=tuple(directory for _, directory in entries),
            )
        )
    return reports


def filter_skill_entries(entries: Sequence[tuple[Skill, Path]], source: SkillSource) -> list[tuple[Skill, Path]]:
    """Filter discovered ``(skill, directory)`` pairs by a source's ``select`` and ``exclude``."""
    selected = [entry for entry in entries if is_selected(entry[0].name, source.select, source.exclude)]
    if not selected and (source.select or source.exclude):
        _no_match(source)
    return selected


def _no_match(source: SkillSource) -> None:
    detail = "matched no skills"
    if source.optional:
        raise CatalogError(detail)
    raise CatalogError(f"source {source.locator!r} {detail}")


def source_root(  # noqa: PLR0911
    source: SkillSource,
    cache_root: Path,
    *,
    base: Path | None = None,
    lock: LockState | None = None,
    offline: bool = False,
) -> tuple[Path | None, str | None]:
    """The directory holding a source's skills, or ``(None, reason)`` when an optional one is unavailable.

    A relative local path is resolved against ``base`` — the directory of the config
    file that declared the skillset — so a configuration describes itself instead of
    the directory the command happened to be run from. Without ``base`` (a skillset
    assembled in code) the path keeps its historical meaning: relative to the
    working directory.

    A repository source resolves its path below the conventional root for its kind
    (``skills/`` or ``skillsets/``) when that directory exists, else below the
    repository root; a path that explicitly started at the repository root does not
    consult the conventional directory.
    """
    if isinstance(source, LocalSource):
        path = source.path.expanduser()
        if not path.is_absolute() and base is not None:
            path = base / path
        if path.is_dir():
            return path, None
        return _unavailable(source, f"does not exist: {path}")
    if lock is not None:
        problem = lock.problem(source, cache_root)
        if problem is not None:
            return _unavailable(source, problem)
    target = source_dir(cache_root, source)
    if not (target / ".git").is_dir():
        if offline:
            return _unavailable(source, "", offline=True)
        return _unavailable(source, _MISSING_GIT)
    if source.kind == "skillsets":
        base_dir, display = target, source.subdir
    else:
        root_name = conventional_root(source.kind)
        if source.from_root:
            base_dir = target
            display = source.subdir
        else:
            conventional = target / root_name
            base_dir = conventional if conventional.is_dir() else target
            display = f"{root_name}/{source.subdir}" if source.subdir and conventional.is_dir() else source.subdir
    root = base_dir / source.subdir if source.subdir else base_dir
    if not root.is_dir():
        return _unavailable(source, f"has no directory {display!r} in the checkout")
    return root, None


def _resolve_skillset_source(
    skillset: Skillset,
    source: SkillSource,
    cache_root: Path,
    *,
    stack: tuple[str, ...],
    lock: LockState | None = None,
    offline: bool = False,
) -> list[SourceReport]:
    """Resolve the remote skillsets a ``kind = "skillsets"`` source selects."""
    if source.locator in stack:
        cycle = " -> ".join((*stack, source.locator))
        raise CatalogError(f"remote skillset sources form a cycle: {cycle}")
    if isinstance(source, GitSource) and lock is not None:
        problem = lock.problem(source, cache_root)
        if problem is not None:
            _root, reason = _unavailable(source, problem)
            return [SourceReport(skillset=skillset.name, source=source, root=None, skipped=reason)]
    if isinstance(source, LocalSource):
        path = source.path.expanduser()
        if not path.is_absolute() and skillset.base is not None:
            path = skillset.base / path
        if not path.exists():
            _root, reason = _unavailable(source, f"does not exist: {path}")
            return [SourceReport(skillset=skillset.name, source=source, root=None, skipped=reason)]
        checkout = path
    else:
        checkout = source_dir(cache_root, source)
        if not (checkout / ".git").is_dir():
            _root, reason = _unavailable(source, "", offline=True) if offline else _unavailable(source, _MISSING_GIT)
            return [SourceReport(skillset=skillset.name, source=source, root=None, skipped=reason)]
    files = _declaration_files(source, checkout)
    if not files:
        expected = ", ".join(declaration.SPELLINGS)
        raise CatalogError(f"source {source.locator!r} does not advertise a skillsets configuration — looked for {expected}")
    try:
        remote = load_config(files)
    except ConfigError as exc:
        raise CatalogError(f"source {source.locator!r}: {exc}") from exc
    selected = [name for name in sorted(remote.skillsets) if is_selected(name, source.select, source.exclude)]
    if not selected:
        detail = "matched no skillsets"
        if source.optional:
            raise CatalogError(detail)
        raise CatalogError(f"source {source.locator!r} {detail}")
    nested: list[SourceReport] = []
    next_stack = (*stack, source.locator)
    for item in expand_skillsets(remote.skillsets, selected):
        nested.extend(_resolve_sources(item, cache_root, stack=next_stack, lock=lock, offline=offline))
    return nested


def _declaration_files(source: SkillSource, checkout: Path) -> tuple[Path, ...]:
    if isinstance(source, LocalSource):
        if checkout.is_file():
            return (checkout,)
        files = declaration.source_files(checkout, subdir=None, from_root=False, conventional="skillsets", include_local=True)
        if files:
            return files
        return tuple(sorted(path for path in checkout.glob("*.toml") if path.is_file()))
    return declaration.source_files(
        checkout,
        subdir=source.subdir,
        from_root=source.from_root,
        conventional="skillsets",
        include_local=False,
    )


def discover_skill_entries(
    root: Path,
    *,
    source: SkillSource | None = None,
    cache_root: Path | None = None,
    base: Path | None = None,
) -> list[tuple[Skill, Path]]:
    """The skills of one source together with the directory each was loaded from."""
    return load_skill_entries(root, _skill_directories(root, source), source=source, cache_root=cache_root, base=base)


def load_skill_entries(
    root: Path,
    directories: Sequence[Path],
    *,
    source: SkillSource | None = None,
    cache_root: Path | None = None,
    base: Path | None = None,
) -> list[tuple[Skill, Path]]:
    """Validate and load skills, returning each with the effective directory (source or derived)."""
    ordered = list(directories)
    for directory in ordered:
        _validate_skill(directory, root, source)
    if source is None or not has_shaping(source):
        return [(_load(path), path) for path in ordered]
    if cache_root is None:
        with tempfile.TemporaryDirectory(prefix="skillsets-derived-") as temporary:
            shaped = shape_skills(source, root, ordered, cache_root=Path(temporary), base=base)
            return [(_load_shaped(path, source), path) for path in shaped]
    shaped = shape_skills(source, root, ordered, cache_root=cache_root, base=base)
    return [(_load_shaped(path, source), path) for path in shaped]


def _source_label(source: SkillSource | None, root: Path) -> str:
    return f"source {source.locator!r}" if source is not None else f"source {str(root)!r}"


def _within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def _skill_directories(root: Path, source: SkillSource | None = None) -> list[Path]:
    if (root / SKILL_FILE).is_file():
        return [root]
    found: list[Path] = []
    label = _source_label(source, root)
    entries = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        depth = len(Path(dirpath).relative_to(root).parts)
        entries += len(dirnames) + len(filenames)
        if entries > MAX_SCAN_ENTRIES:
            raise CatalogError(f"{label} has more than {MAX_SCAN_ENTRIES} entries — limit {MAX_SCAN_ENTRIES} per source scan")
        base = Path(dirpath)
        dirnames[:] = sorted(name for name in dirnames if not name.startswith(".") and not (base / name).is_symlink())
        if depth >= MAX_DEPTH:
            dirnames.clear()
        if SKILL_FILE in filenames and depth > 0:
            found.append(base)
            dirnames.clear()
    found.sort(key=lambda path: (len(path.relative_to(root).parts), str(path.relative_to(root)).lower()))
    return found


def _validate_skill(path: Path, root: Path, source: SkillSource | None) -> None:
    label = _source_label(source, root)
    if not _within(path, root):
        raise CatalogError(f"{label}: skill directory {str(path)!r} escapes the source root")
    submodules = tuple(link for link in _submodules(root) if _within(link, root))
    entries = 0
    total = 0
    stack: list[tuple[Path, str]] = [(path, "")]
    while stack:
        current, relative = stack.pop()
        try:
            children = sorted(os.scandir(current), key=lambda entry: entry.name)
        except OSError as exc:
            raise CatalogError(f"{label}: cannot read skill directory {str(current)!r}: {exc}") from exc
        for entry in children:
            entries += 1
            if entries > MAX_SKILL_ENTRIES:
                raise CatalogError(f"{label}: skill {path.name!r} has more than {MAX_SKILL_ENTRIES} entries — limit {MAX_SKILL_ENTRIES}")
            child = Path(entry.path)
            name = f"{relative}/{entry.name}" if relative else entry.name
            for linked in submodules:
                if _within(child, linked):
                    raise CatalogError(f"{label}: submodule/gitlink {linked.relative_to(root.resolve()).as_posix()!r} is not supported")
            if entry.is_symlink():
                if not _within(child, root):
                    raise CatalogError(f"{label}: symlink {name!r} points outside the source root")
                continue
            if entry.is_dir(follow_symlinks=False):
                stack.append((child, name))
                continue
            if entry.is_file(follow_symlinks=False):
                size = entry.stat(follow_symlinks=False).st_size
                if size > MAX_SKILL_FILE_BYTES:
                    raise CatalogError(f"{label}: file {name!r} is {size} bytes — limit {MAX_SKILL_FILE_BYTES} bytes per file")
                total += size
                if total > MAX_SKILL_BYTES:
                    raise CatalogError(f"{label}: total size {total} bytes — limit {MAX_SKILL_BYTES} bytes per skill")


def _submodules(root: Path) -> tuple[Path, ...]:
    repo = git.repo_root(root)
    if repo is None:
        return ()
    try:
        paths = git.submodule_paths(repo)
    except git.GitError:
        return ()
    return tuple(repo / item for item in paths)


def _unavailable(source: SkillSource, reason: str, *, offline: bool = False) -> tuple[None, str]:
    if offline:
        message = f"offline: cache is missing {source.locator!r} — run skillsets-mcp sync when online"
        if source.optional:
            return None, message
        raise CatalogError(message)
    if source.optional:
        return None, reason
    raise CatalogError(f"source {source.locator!r} {reason}")


def _load(path: Path) -> Skill:
    try:
        return Skill.from_directory(path)
    except Exception as exc:
        raise CatalogError(f"{path}: {exc}") from exc


def _load_shaped(path: Path, source: SkillSource) -> Skill:
    try:
        return Skill.from_directory(path)
    except Exception as exc:
        raise CatalogError(f"source {source.locator!r}: skill {path.name!r}: {exc}") from exc
