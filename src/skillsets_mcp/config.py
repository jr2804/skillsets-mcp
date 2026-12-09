"""Load the mise-style configuration hierarchy of groups and skillsets."""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from config_hierarchy import Hierarchy, HierarchyError, SingleEntry, TableEntry, load

from skillsets_mcp.errors import ConfigError
from skillsets_mcp.sources import SkillSource, parse_source

CONFIG_ENV = "SKILLSETS_CONFIG"
APP_NAME = "skillsets"

HIERARCHY = Hierarchy.for_app(
    APP_NAME,
    system_root=None,
    search_parents=False,
    use_xdg=False,
)


@dataclass(frozen=True)
class Group:
    """A named collection of skills: its own sources plus referenced groups."""

    name: str
    sources: tuple[SkillSource, ...]
    groups: tuple[str, ...] = ()
    #: The directory of the file that declared the group; relative local sources
    #: resolve against it, never against the working directory.
    base: Path | None = None


@dataclass(frozen=True)
class Skillset:
    """The set of groups one server serves; the closest definition wins."""

    name: str
    title: str
    description: str
    groups: tuple[str, ...] | None
    path: Path


@dataclass(frozen=True)
class Config:
    """Everything loaded from the configuration files."""

    groups: Mapping[str, Group]
    skillsets: tuple[Skillset, ...]
    files: tuple[Path, ...]
    overridden: tuple[Skillset, ...] = ()

    def select(self, name: str | None = None) -> Skillset:
        """The skillset to serve: ``name``, or the only declared one."""
        if name is not None:
            for skillset in self.skillsets:
                if skillset.name == name:
                    return skillset
            declared = ", ".join(skillset.name for skillset in self.skillsets) or "none"
            raise ConfigError(f"unknown skillset {name!r} — declared: {declared}")
        if len(self.skillsets) == 1:
            return self.skillsets[0]
        declared = ", ".join(skillset.name for skillset in self.skillsets)
        raise ConfigError(f"several skillsets declared ({declared}) — pass --skillset")

    @property
    def skillset(self) -> Skillset:
        """The skillset a server serves when none is named."""
        return self.select()


def config_paths(
    option: Sequence[Path] | None = None,
    *,
    cwd: Path | None = None,
    home: Path | None = None,
) -> list[Path]:
    """The configuration files: `--config`, `SKILLSETS_CONFIG` or the discovered hierarchy."""
    entries = _entries(option)
    if entries:
        try:
            files = HIERARCHY.expand(entries)
        except HierarchyError as exc:
            raise ConfigError(str(exc)) from exc
        if not files:
            where = ", ".join(str(entry) for entry in entries)
            raise ConfigError(f"no configuration found in {where} — expected {HIERARCHY.entry} or *.toml files")
        return files
    base = cwd or Path.cwd()
    home_dir = home or Path.home()
    files = discover_config(base, home_dir)
    if not files:
        raise ConfigError(_missing(base, home_dir))
    return files


def _missing(cwd: Path, home: Path) -> str:
    """Name the package's own write targets, never a hand-written file list."""
    locations = HIERARCHY.locations(cwd=cwd, home=home)
    project = next(
        (location.path for location in locations if location.scope == "project" and not location.local and not location.dropin),
        None,
    )
    user = HIERARCHY.writable_location("user", cwd=cwd, home=home)
    return f"no configuration found — create {project or cwd / HIERARCHY.entry} or {user or home / HIERARCHY.entry} — or pass --config"


def discover_config(cwd: Path, home: Path) -> list[Path]:
    """The project files, then the project config.toml + conf.d, then the global ones."""
    return HIERARCHY.discover(cwd=cwd, home=home)


def load_config(paths: Sequence[Path]) -> Config:
    """Read every file, merging groups and rejecting duplicate definitions."""
    try:
        merged = load(paths)
        entries, duplicates = merged.tables("groups")
        named, named_overridden = merged.tables("skillsets")
        selected, overridden = merged.single("skillset")
    except HierarchyError as exc:
        raise ConfigError(str(exc)) from exc
    for config in merged.files:
        _no_unknown(config.data, {"groups", "skillset", "skillsets"}, str(config.path))
    if duplicates:
        duplicate = duplicates[0]
        raise ConfigError(f"group {duplicate.name!r} is defined twice: {duplicate.kept.path} and {duplicate.dropped.path}")
    groups = {name: _group(entry) for name, entry in entries.items()}
    _validate_group_graph(groups)
    declared: list[Skillset] = []
    if selected is not None:
        declared.append(_skillset(selected))
    declared.extend(_named_skillset(name, named[name]) for name in sorted(named))
    if not declared:
        where = ", ".join(str(path) for path in paths)
        raise ConfigError(f"no [skillset] or [skillsets.<name>] defined in {where}")
    seen: dict[str, Skillset] = {}
    for skillset in declared:
        kept = seen.get(skillset.name)
        if kept is not None:
            raise ConfigError(f"skillset {skillset.name!r} is declared twice: {kept.path} and {skillset.path}")
        seen[skillset.name] = skillset
    dropped = [_skillset(entry) for entry in overridden]
    dropped.extend(_named_skillset(duplicate.name, duplicate.dropped) for duplicate in named_overridden)
    for skillset in (*declared, *dropped):
        _validate_groups(skillset, groups)
    return Config(
        groups=groups,
        skillsets=tuple(declared),
        files=tuple(config.path for config in merged.files),
        overridden=tuple(dropped),
    )


def _entries(option: Sequence[Path] | None) -> list[Path]:
    if option:
        return [Path(entry).expanduser() for entry in option]
    raw = os.environ.get(CONFIG_ENV, "")
    return [Path(part).expanduser() for part in raw.split(os.pathsep) if part]


def _group(entry: TableEntry) -> Group:
    where = f"{entry.path}: group {entry.name!r}"
    _no_unknown(entry.body, {"sources", "groups"}, where)
    sources = _sources(entry.body, where)
    groups = _string_list(entry.body, "groups", where) if "groups" in entry.body else ()
    if not sources and not groups:
        raise ConfigError(f"{where}: needs 'sources', 'groups', or both")
    return Group(name=entry.name, sources=sources, groups=groups, base=entry.path.parent)


def _sources(body: Mapping[str, Any], where: str) -> tuple[SkillSource, ...]:
    raw = body.get("sources")
    if raw is None:
        return ()
    if not isinstance(raw, list) or not raw:
        raise ConfigError(f"{where}: 'sources' must be a non-empty list")
    return tuple(parse_source(item, where=where) for item in raw)


def _skillset(entry: SingleEntry) -> Skillset:
    where = f"{entry.path}: [skillset]"
    _no_unknown(entry.body, {"name", "title", "description", "groups"}, where)
    name = _optional_string(entry.body, "name", where) or entry.path.stem
    return Skillset(
        name=name,
        title=_optional_string(entry.body, "title", where) or name,
        description=_optional_string(entry.body, "description", where) or "",
        groups=_string_list(entry.body, "groups", where) if "groups" in entry.body else None,
        path=entry.path,
    )


def _named_skillset(name: str, entry: TableEntry) -> Skillset:
    where = f"{entry.path}: [skillsets.{name}]"
    _no_unknown(entry.body, {"title", "description", "groups"}, where)
    return Skillset(
        name=name,
        title=_optional_string(entry.body, "title", where) or name,
        description=_optional_string(entry.body, "description", where) or "",
        groups=_string_list(entry.body, "groups", where) if "groups" in entry.body else None,
        path=entry.path,
    )


def _validate_groups(skillset: Skillset, groups: Mapping[str, Group]) -> None:
    if skillset.groups is None:
        return
    unknown = [name for name in skillset.groups if name not in groups]
    if unknown:
        known = ", ".join(sorted(groups)) or "none"
        raise ConfigError(f"skillset {skillset.name!r} names unknown group(s) {', '.join(unknown)} — known: {known}")
    for index, name in enumerate(skillset.groups):
        if name in skillset.groups[:index]:
            raise ConfigError(f"skillset {skillset.name!r} names group {name!r} twice")


def _validate_group_graph(groups: Mapping[str, Group]) -> None:
    """Reject unknown references, duplicates in one list, and cycles."""
    for group in groups.values():
        unknown = [name for name in group.groups if name not in groups]
        if unknown:
            known = ", ".join(sorted(groups)) or "none"
            raise ConfigError(f"group {group.name!r} names unknown group(s) {', '.join(unknown)} — known: {known}")
        for index, name in enumerate(group.groups):
            if name in group.groups[:index]:
                raise ConfigError(f"group {group.name!r} names group {name!r} twice")
    for name in groups:
        _check_cycle(groups, name, ())


def _check_cycle(groups: Mapping[str, Group], name: str, path: tuple[str, ...]) -> None:
    if name in path:
        cycle = (*path[path.index(name) :], name)
        raise ConfigError(f"groups form a cycle: {' -> '.join(cycle)}")
    for child in groups[name].groups:
        _check_cycle(groups, child, (*path, name))


def _no_unknown(data: Mapping[str, Any], allowed: set[str], where: str) -> None:
    unknown = set(data) - allowed
    if unknown:
        raise ConfigError(f"{where}: unknown key(s): {', '.join(sorted(unknown))} — expected: {', '.join(sorted(allowed))}")


def _optional_string(body: Mapping[str, Any], key: str, where: str) -> str:
    value = body.get(key)
    if value is None:
        return ""
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{where}: '{key}' must be a non-empty string")
    return value


def _string_list(body: Mapping[str, Any], key: str, where: str) -> tuple[str, ...]:
    value = body.get(key)
    if not isinstance(value, list) or not value:
        raise ConfigError(f"{where}: '{key}' must be a non-empty list of names")
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ConfigError(f"{where}: '{key}' must contain non-empty names")
    return tuple(value)
