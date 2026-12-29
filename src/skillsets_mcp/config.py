"""Load the mise-style configuration hierarchy of skillsets."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from config_hierarchy import HierarchyError, TableEntry, load

from skillsets_mcp import declaration
from skillsets_mcp.cache import LockState, source_dir
from skillsets_mcp.declaration import HIERARCHY
from skillsets_mcp.errors import ConfigError
from skillsets_mcp.sources import BUILTIN_BACKENDS, Backend, GitSource, SkillSource, parse_source, validate_backend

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
    #: Built-in and configured repository backends.
    backends: Mapping[str, Backend] = field(default_factory=dict)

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
    option: Sequence[Path | str] | None = None,
    *,
    cwd: Path | None = None,
    home: Path | None = None,
) -> list[Path]:
    """The local configuration files: `--config`, `SKILLSETS_CONFIG` or the discovered hierarchy."""
    entries = config_entries(option, cwd=cwd, home=home)
    remote = [entry for entry in entries if isinstance(entry, GitSource)]
    if remote:
        locators = ", ".join(source.locator for source in remote)
        raise ConfigError(f"configuration source {locators} needs a cache — run skillsets-mcp sync")
    return [entry for entry in entries if isinstance(entry, Path)]


def load_configuration(
    option: Sequence[Path | str] | None = None,
    *,
    cache_root: Path,
    cwd: Path | None = None,
    home: Path | None = None,
    lock: LockState | None = None,
    offline: bool = False,
) -> Config:
    """Load local files and cached remote declaration sources into one configuration."""
    entries = config_entries(option, cwd=cwd, home=home)
    return load_config(config_files(entries, cache_root, lock=lock, offline=offline))


def config_entries(
    option: Sequence[Path | str] | None = None,
    *,
    cwd: Path | None = None,
    home: Path | None = None,
) -> list[Path | GitSource]:
    """Local files and remote repository declaration sources, in declaration order."""
    raw = _raw_entries(option)
    if not raw:
        base = cwd or Path.cwd()
        home_dir = home or Path.home()
        files = discover_config(base, home_dir)
        if not files:
            raise ConfigError(_missing(base, home_dir))
        return list(files)
    entries: list[Path | GitSource] = []
    local: list[Path] = []

    def flush() -> None:
        if not local:
            return
        try:
            files = HIERARCHY.expand(local)
        except HierarchyError as exc:
            raise ConfigError(str(exc)) from exc
        if not files:
            where = ", ".join(str(entry) for entry in local)
            raise ConfigError(f"no configuration found in {where} — expected {HIERARCHY.entry} or *.toml files")
        entries.extend(files)
        local.clear()

    for item in raw:
        parsed = _config_source(item)
        if isinstance(parsed, GitSource):
            flush()
            entries.append(parsed)
        else:
            local.append(parsed)
    flush()
    return entries


def config_files(
    entries: Sequence[Path | GitSource],
    cache_root: Path,
    *,
    lock: LockState | None = None,
    offline: bool = False,
) -> list[Path]:
    """Expand every remote declaration source from the cache; local files pass through."""
    files: list[Path] = []
    for entry in entries:
        if isinstance(entry, Path):
            files.append(entry)
        else:
            files.extend(remote_config_files(entry, cache_root, lock=lock, offline=offline))
    return files


def remote_config_files(
    source: GitSource,
    cache_root: Path,
    *,
    lock: LockState | None = None,
    offline: bool = False,
) -> tuple[Path, ...]:
    """The declaration files of one remote repository, read from the cache only."""
    if lock is not None:
        problem = lock.problem(source, cache_root)
        if problem is not None:
            raise ConfigError(f"source {source.locator!r} {problem}")
    target = source_dir(cache_root, source)
    if not (target / ".git").is_dir():
        if offline:
            raise ConfigError(f"offline: cache is missing {source.locator!r} — run skillsets-mcp sync when online")
        raise ConfigError(f"source {source.locator!r} is not synced — run skillsets-mcp sync")
    files = declaration.source_files(target, subdir=source.subdir, from_root=source.from_root, include_local=False)
    if not files:
        expected = ", ".join(declaration.SPELLINGS)
        raise ConfigError(f"{source.locator!r} does not advertise a skillsets configuration — looked for {expected}")
    return files


def _raw_entries(option: Sequence[Path | str] | None) -> list[Path | str]:
    if option:
        return list(option)
    raw = os.environ.get(CONFIG_ENV, "")
    return [part for part in raw.split(os.pathsep) if part]


def _config_source(entry: Path | str) -> Path | GitSource:
    text = str(entry)
    if _looks_remote(text):
        parsed = parse_source(text, where="config", default_kind="skillsets")
        if isinstance(parsed, GitSource):
            return parsed
    return Path(text).expanduser()


def _looks_remote(text: str) -> bool:
    if text.startswith(("/", "~", "./", "../", ".\\", "..\\")) or re.match(r"^[A-Za-z]:[\\/]", text):
        return False
    if re.match(r"^(?:https?|git|ssh|file)://", text, re.IGNORECASE) or text.startswith("git@"):
        return True
    return re.match(r"^[a-z][a-z0-9-]*:", text) is not None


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
        backend_entries, _ = merged.tables("backends")
    except HierarchyError as exc:
        raise ConfigError(str(exc)) from exc
    for config in merged.files:
        _no_unknown(config.data, {"skillsets", "backends"}, str(config.path))
    backends = dict(BUILTIN_BACKENDS)
    for name, entry in backend_entries.items():
        where = f"{entry.path}: backend {name!r}"
        if name in BUILTIN_BACKENDS:
            raise ConfigError(f"{where}: built-in backend {name!r} cannot be overridden")
        backends[name] = validate_backend(name, entry.body, where)
    skillsets = {name: _skillset(name, entry, backends) for name, entry in entries.items()}
    if not skillsets:
        where = ", ".join(str(path) for path in paths)
        raise ConfigError(f"no [skillsets.<name>] defined in {where}")
    _validate_graph(skillsets)
    return Config(
        skillsets=skillsets,
        files=tuple(config.path for config in merged.files),
        shadowed=tuple(Shadowed(name=duplicate.name, path=duplicate.dropped.path) for duplicate in overridden),
        backends=backends,
    )


def _skillset(name: str, entry: TableEntry, backends: Mapping[str, Backend]) -> Skillset:
    where = f"{entry.path}: skillset {name!r}"
    _no_unknown(entry.body, KEYS, where)
    sources = _sources(entry.body, where, backends)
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


def _sources(body: Mapping[str, Any], where: str, backends: Mapping[str, Backend]) -> tuple[SkillSource, ...]:
    raw = body.get("sources")
    if raw is None:
        return ()
    if not isinstance(raw, list) or not raw:
        raise ConfigError(f"{where}: 'sources' must be a non-empty list")
    return tuple(parse_source(item, where=where, backends=backends) for item in raw)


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
