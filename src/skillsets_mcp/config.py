"""Load the mise-style configuration hierarchy of skillsets."""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from config_hierarchy import HierarchyError, TableEntry, load

from skillsets_mcp import declaration
from skillsets_mcp.declaration import HIERARCHY
from skillsets_mcp.errors import ConfigError
from skillsets_mcp.sources import SkillSource, parse_source

CONFIG_ENV = "SKILLSETS_CONFIG"
APP_NAME = "skillsets"

#: The keys one ``[skillsets.<name>]`` table may carry.
KEYS = frozenset({"sources", "include", "title", "description"})


@dataclass(frozen=True)
class Skillset:
    """A named set of skills: the sources it declares plus the skillsets it includes.

    A skillset resolves to a duplicate-free set of skills — a name provided twice is
    an error, never a silent shadow. ``title`` and ``description`` only matter
    when the skillset is the one a server serves.
    """

    name: str
    sources: tuple[SkillSource, ...]
    include: tuple[str, ...] = ()
    title: str = ""
    description: str = ""
    #: The directory of the file that declared the skillset; relative local sources
    #: resolve against it, never against the working directory.
    base: Path | None = None
    #: The file that declared the winning definition.
    path: Path | None = None


@dataclass(frozen=True)
class Shadowed:
    """A definition a closer file replaced; it is never parsed further and resolves to nothing."""

    name: str
    path: Path


@dataclass(frozen=True)
class Config:
    """Everything loaded from the configuration files."""

    skillsets: Mapping[str, Skillset]
    files: tuple[Path, ...]
    #: Definitions a closer file shadowed; inert, and reported by ``check``.
    shadowed: tuple[Shadowed, ...] = ()

    @property
    def roots(self) -> tuple[str, ...]:
        """The skillsets nothing includes — the ones a server can default to."""
        included = {child for skillset in self.skillsets.values() for child in skillset.include}
        return tuple(sorted(name for name in self.skillsets if name not in included))

    def select(self, name: str | None = None) -> Skillset:
        """The skillset to serve: ``name``, or the only one nothing includes."""
        if name is not None:
            skillset = self.skillsets.get(name)
            if skillset is None:
                declared = ", ".join(sorted(self.skillsets)) or "none"
                raise ConfigError(f"unknown skillset {name!r} — declared: {declared}")
            return skillset
        roots = self.roots
        if len(roots) == 1:
            return self.skillsets[roots[0]]
        raise ConfigError(f"several skillsets can be served ({', '.join(roots)}) — pass --skillset")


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
    """The project declaration, then the global ones.

    The project declaration is what `install` reads from a checkout, so both
    surfaces see one configuration of a repository.
    """
    return declaration.scope_files(cwd, home)


def load_config(paths: Sequence[Path]) -> Config:
    """Read every file; the closest definition of a skillset wins."""
    try:
        merged = load(paths)
        entries, overridden = merged.tables("skillsets")
    except HierarchyError as exc:
        raise ConfigError(str(exc)) from exc
    for config in merged.files:
        _no_unknown(config.data, {"skillsets"}, str(config.path))
    skillsets = {name: _skillset(name, entry) for name, entry in entries.items()}
    if not skillsets:
        where = ", ".join(str(path) for path in paths)
        raise ConfigError(f"no [skillsets.<name>] defined in {where}")
    _validate_graph(skillsets)
    return Config(
        skillsets=skillsets,
        files=tuple(config.path for config in merged.files),
        shadowed=tuple(Shadowed(name=duplicate.name, path=duplicate.dropped.path) for duplicate in overridden),
    )


def _entries(option: Sequence[Path] | None) -> list[Path]:
    if option:
        return [Path(entry).expanduser() for entry in option]
    raw = os.environ.get(CONFIG_ENV, "")
    return [Path(part).expanduser() for part in raw.split(os.pathsep) if part]


def _skillset(name: str, entry: TableEntry) -> Skillset:
    where = f"{entry.path}: skillset {name!r}"
    _no_unknown(entry.body, KEYS, where)
    sources = _sources(entry.body, where)
    include = _string_list(entry.body, "include", where) if "include" in entry.body else ()
    if not sources and not include:
        raise ConfigError(f"{where}: needs 'sources', 'include', or both")
    return Skillset(
        name=name,
        sources=sources,
        include=include,
        title=_optional_string(entry.body, "title", where),
        description=_optional_string(entry.body, "description", where),
        base=entry.path.parent,
        path=entry.path,
    )


def _sources(body: Mapping[str, Any], where: str) -> tuple[SkillSource, ...]:
    raw = body.get("sources")
    if raw is None:
        return ()
    if not isinstance(raw, list) or not raw:
        raise ConfigError(f"{where}: 'sources' must be a non-empty list")
    return tuple(parse_source(item, where=where) for item in raw)


def _validate_graph(skillsets: Mapping[str, Skillset]) -> None:
    """Reject unknown includes, the same include twice in one list, and cycles."""
    for skillset in skillsets.values():
        unknown = [name for name in skillset.include if name not in skillsets]
        if unknown:
            known = ", ".join(sorted(skillsets)) or "none"
            raise ConfigError(f"skillset {skillset.name!r} includes unknown skillset(s) {', '.join(unknown)} — known: {known}")
        for index, name in enumerate(skillset.include):
            if name in skillset.include[:index]:
                raise ConfigError(f"skillset {skillset.name!r} includes {name!r} twice")
    for name in skillsets:
        _check_cycle(skillsets, name, ())


def _check_cycle(skillsets: Mapping[str, Skillset], name: str, path: tuple[str, ...]) -> None:
    if name in path:
        cycle = (*path[path.index(name) :], name)
        raise ConfigError(f"skillsets form a cycle: {' -> '.join(cycle)}")
    for child in skillsets[name].include:
        _check_cycle(skillsets, child, (*path, name))


def _no_unknown(data: Mapping[str, Any], allowed: set[str] | frozenset[str], where: str) -> None:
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
