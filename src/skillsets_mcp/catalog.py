"""Resolve the sources of the active skillset into the skills it serves."""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from fastmcp import Skill

from skillsets_mcp.cache import source_dir
from skillsets_mcp.config import Config, Group, Skillset
from skillsets_mcp.errors import CatalogError
from skillsets_mcp.sources import GitSource, LocalSource, SkillSource

SKILL_FILE = "SKILL.md"
MAX_DEPTH = 3


@dataclass(frozen=True)
class SourceReport:
    """What one source produced, or why an optional source was skipped."""

    group: str
    source: SkillSource
    root: Path | None
    skills: tuple[Skill, ...] = ()
    skipped: str | None = None


@dataclass(frozen=True)
class Resolution:
    """A skillset's sources and the skills they resolve to."""

    skillset: Skillset
    sources: tuple[SourceReport, ...]
    skills: tuple[Skill, ...]


def resolve_skillset(config: Config, cache_root: Path, name: str | None = None) -> Resolution:
    """Resolve one skillset (``name`` or the default), in declaration order."""
    skillset = config.select(name)
    names = skillset.groups if skillset.groups is not None else tuple(config.groups)
    reports = _resolve_groups(config.groups, names, cache_root)
    merged = merge_reports(reports)
    skills = list(merged.values())
    if not skills:
        hint = " — run skillsets-mcp sync" if any(isinstance(report.source, GitSource) for report in reports) else ""
        raise CatalogError(f"skillset {skillset.name!r} resolved to 0 skills{hint}")
    return Resolution(skillset=skillset, sources=tuple(reports), skills=tuple(skills))


def resolve_group(groups: Mapping[str, Group], name: str, cache_root: Path) -> list[SourceReport]:
    """Resolve one group, including the groups it references."""
    return _resolve_groups(groups, [name], cache_root)


def _resolve_groups(groups: Mapping[str, Group], names: Sequence[str], cache_root: Path) -> list[SourceReport]:
    reports: list[SourceReport] = []
    for group in expand_groups(groups, names):
        reports.extend(_resolve_sources(group, cache_root))
    return reports


def expand_groups(groups: Mapping[str, Group], names: Sequence[str]) -> list[Group]:
    """Expand group references: referenced groups first, then the group, each once."""
    expanded: list[Group] = []
    seen: set[str] = set()

    def visit(name: str) -> None:
        if name in seen:
            return
        seen.add(name)
        group = groups[name]
        for child in group.groups:
            visit(child)
        expanded.append(group)

    for name in names:
        visit(name)
    return expanded


def _resolve_sources(group: Group, cache_root: Path) -> list[SourceReport]:
    """Resolve every source of one group, in declaration order."""
    reports: list[SourceReport] = []
    for source in group.sources:
        root, reason = source_root(source, cache_root, base=group.base)
        if root is None:
            reports.append(SourceReport(group=group.name, source=source, root=None, skipped=reason))
            continue
        try:
            found = discover_skills(root)
        except CatalogError as exc:
            if not source.optional:
                raise
            reports.append(SourceReport(group=group.name, source=source, root=root, skipped=str(exc)))
            continue
        reports.append(SourceReport(group=group.name, source=source, root=root, skills=tuple(found)))
    return reports


def source_root(
    source: SkillSource, cache_root: Path, *, base: Path | None = None
) -> tuple[Path | None, str | None]:
    """The directory holding a source's skills, or ``(None, reason)`` when an optional one is unavailable.

    A relative local path is resolved against ``base`` — the directory of the config
    file that declared the group — so a configuration describes itself instead of
    the directory the command happened to be run from. Without ``base`` (a group
    assembled in code) the path keeps its historical meaning: relative to the
    working directory.
    """
    if isinstance(source, LocalSource):
        path = source.path.expanduser()
        if not path.is_absolute() and base is not None:
            path = base / path
        if path.is_dir():
            return path, None
        return _unavailable(source, f"does not exist: {path}")
    target = source_dir(cache_root, source)
    if not (target / ".git").is_dir():
        return _unavailable(source, "is not synced — run skillsets-mcp sync")
    root = target / source.subdir if source.subdir else target
    if not root.is_dir():
        return _unavailable(source, f"has no directory {source.subdir!r} in the checkout")
    return root, None


def discover_skills(root: Path) -> list[Skill]:
    """The skills of one source: the root itself, or a container scanned up to three levels."""
    if (root / SKILL_FILE).is_file():
        return [_load(root)]
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        depth = len(Path(dirpath).relative_to(root).parts)
        dirnames[:] = sorted(name for name in dirnames if not name.startswith("."))
        if depth >= MAX_DEPTH:
            dirnames.clear()
        if SKILL_FILE in filenames and depth > 0:
            found.append(Path(dirpath))
            dirnames.clear()
    found.sort(key=lambda path: (len(path.relative_to(root).parts), str(path.relative_to(root)).lower()))
    return [_load(path) for path in found]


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


def _unavailable(source: SkillSource, reason: str) -> tuple[None, str]:
    if source.optional:
        return None, reason
    raise CatalogError(f"source {source.locator!r} {reason}")


def _load(path: Path) -> Skill:
    try:
        return Skill.from_directory(path)
    except Exception as exc:
        raise CatalogError(f"{path}: {exc}") from exc
