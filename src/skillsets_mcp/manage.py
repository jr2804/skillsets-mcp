"""Create, edit and delete skillsets in the local configuration files.

This is the write side of the declaration: `install` renders a repository's
skillsets into a file, and these functions maintain skillsets by hand — the
CLI verbs and the MCP manage tools both call them, so all three surfaces
write the same files with the same rules.

Where a change lands:

- ``scope="project"`` (the default) writes to the project's own files,
  ``scope="user"`` (also spelled ``global``) to ``~/.config/skillsets/``.
- An explicit ``file`` always wins over the scope default.
- Editing or deleting an existing skillset edits the file that holds its
  *winning* definition — the closest file in the discovery order — because a
  same-named table in another file replaces the whole definition rather than
  extending it. Adding a source therefore extends the effective skillset,
  instead of being shadowed by the definition it meant to extend.
- Creating a skillset with no ``file`` appends it to the closest existing
  project file, or to the user layer's ``config.toml``; a project that
  declares nothing yet gets ``skillsets.local.toml``.

Only the touched table is rewritten (canonically); the rest of the file —
comments, other tables, ``[backends.*]`` — is left byte-identical. Every
write is validated against the merged configuration and rolled back when the
result would not load.
"""

from __future__ import annotations

import difflib
import json
import os
import re
import tempfile
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from skillsets_mcp import declaration, discover
from skillsets_mcp.cache import is_offline, resolve_cache
from skillsets_mcp.config import Config, load_config
from skillsets_mcp.errors import ConfigError, SkillsetsError
from skillsets_mcp.sources import BUILTIN_BACKENDS, Backend, SkillSource, parse_source, validate_backend

SCOPES = ("project", "user")

_HEADER = re.compile(r'^\s*\[skillsets\.(?:"((?:\\.|[^"])*)"|([A-Za-z0-9_-]+))\]\s*(?:#.*)?$')
_TABLE_KEYS = ("title", "description", "sources", "include")
_SOURCE_KEYS = (
    "path",
    "ref",
    "optional",
    "kind",
    "select",
    "exclude",
    "omit",
    "frontmatter",
    "frontmatter_remove",
    "patches",
)
_BARE_KEY = re.compile(r"^[A-Za-z0-9_-]+$")

#: One ``sources`` entry as a caller writes it: a locator string, or a table.
SourceSpec = str | Mapping[str, Any]


@dataclass(frozen=True)
class Change:
    """One computed manage change: its file, old and new text, and unified diff."""

    path: Path
    before: str
    after: str

    @property
    def changed(self) -> bool:
        """Whether the operation changes the file at all."""
        return self.before != self.after

    def diff(self) -> str:
        """A unified diff between the file before and after the change."""
        if not self.changed:
            return ""
        return "".join(
            difflib.unified_diff(
                self.before.splitlines(keepends=True),
                self.after.splitlines(keepends=True),
                fromfile=str(self.path),
                tofile=str(self.path),
            )
        )


@dataclass(frozen=True)
class Manager:
    """The manage operations bound to one working directory and home.

    The MCP server holds one for the directory it was launched from, so its
    tools need no location arguments; the CLI passes the same defaults.
    """

    cwd: Path | None = None
    home: Path | None = None

    def create_skillset(
        self,
        name: str,
        *,
        sources: Sequence[SourceSpec] = (),
        include: Sequence[str] = (),
        title: str = "",
        description: str = "",
        scope: str = "project",
        file: Path | None = None,
        dry_run: bool = False,
    ) -> Change:
        """Create a skillset; see :func:`create_skillset`."""
        return create_skillset(
            name,
            sources=sources,
            include=include,
            title=title,
            description=description,
            scope=scope,
            file=file,
            dry_run=dry_run,
            cwd=self.cwd,
            home=self.home,
        )

    def edit_skillset(
        self,
        name: str,
        *,
        title: str | None = None,
        description: str | None = None,
        scope: str = "project",
        file: Path | None = None,
        dry_run: bool = False,
    ) -> Change:
        """Edit a skillset's properties; see :func:`edit_skillset`."""
        return edit_skillset(
            name,
            title=title,
            description=description,
            scope=scope,
            file=file,
            dry_run=dry_run,
            cwd=self.cwd,
            home=self.home,
        )

    def delete_skillset(self, name: str, *, scope: str = "project", file: Path | None = None, dry_run: bool = False) -> Change:
        """Delete a skillset; see :func:`delete_skillset`."""
        return delete_skillset(name, scope=scope, file=file, dry_run=dry_run, cwd=self.cwd, home=self.home)

    def add_source(
        self,
        name: str,
        source: SourceSpec,
        *,
        scope: str = "project",
        file: Path | None = None,
        dry_run: bool = False,
        all_: bool = False,
        ref: str | None = None,
        select: Sequence[str] = (),
        exclude: Sequence[str] = (),
        cache_root: Path | None = None,
        offline: bool = False,
    ) -> Change:
        """Add a source — or every skill of a repository with ``all_`` — to a skillset; see :func:`add_source`."""
        return add_source(
            name,
            source,
            scope=scope,
            file=file,
            dry_run=dry_run,
            cwd=self.cwd,
            home=self.home,
            all_=all_,
            ref=ref,
            select=select,
            exclude=exclude,
            cache_root=cache_root,
            offline=offline,
        )

    def remove_source(self, name: str, source: SourceSpec, *, scope: str = "project", file: Path | None = None, dry_run: bool = False) -> Change:
        """Remove a source from a skillset; see :func:`remove_source`."""
        return remove_source(name, source, scope=scope, file=file, dry_run=dry_run, cwd=self.cwd, home=self.home)

    def add_include(self, name: str, included: str, *, scope: str = "project", file: Path | None = None, dry_run: bool = False) -> Change:
        """Include another skillset; see :func:`add_include`."""
        return add_include(name, included, scope=scope, file=file, dry_run=dry_run, cwd=self.cwd, home=self.home)

    def remove_include(self, name: str, included: str, *, scope: str = "project", file: Path | None = None, dry_run: bool = False) -> Change:
        """Stop including a skillset; see :func:`remove_include`."""
        return remove_include(name, included, scope=scope, file=file, dry_run=dry_run, cwd=self.cwd, home=self.home)


def frontmatter_values(entries: Sequence[str]) -> dict[str, Any]:
    """Parse ``KEY=VALUE`` frontmatter overrides; values use TOML when they parse, else strings."""
    values: dict[str, Any] = {}
    for entry in entries:
        key, separator, raw = entry.partition("=")
        key = key.strip()
        if not separator or not key:
            raise ConfigError(f"--frontmatter expects KEY=VALUE, got {entry!r}")
        try:
            value = tomllib.loads(f"value = {raw}")["value"]
        except tomllib.TOMLDecodeError:
            value = raw
        values[key] = value
    return values


def create_skillset(
    name: str,
    *,
    sources: Sequence[SourceSpec] = (),
    include: Sequence[str] = (),
    title: str = "",
    description: str = "",
    scope: str = "project",
    file: Path | None = None,
    dry_run: bool = False,
    cwd: Path | None = None,
    home: Path | None = None,
) -> Change:
    """Append a new ``[skillsets.<name>]`` table; return the change (written unless ``dry_run``)."""
    _check_name(name)
    if not isinstance(sources, Sequence) or isinstance(sources, str):
        raise ConfigError(f"skillset {name!r}: 'sources' must be a list of sources")
    if not isinstance(include, Sequence) or isinstance(include, str):
        raise ConfigError(f"skillset {name!r}: 'include' must be a list of skillset names")
    if not sources and not include:
        raise ConfigError(f"skillset {name!r}: needs 'sources', 'include', or both")
    table: dict[str, Any] = {}
    for key, value in (("title", title), ("description", description)):
        if value:
            if not isinstance(value, str):
                raise ConfigError(f"skillset {name!r}: '{key}' must be a string")
            table[key] = value
    root, home_dir = _root(cwd), _home(home)
    effective, before_ok = _effective_state(root, home_dir)
    if effective is not None and name in effective.skillsets:
        existing = effective.skillsets[name]
        where = f" in {existing.path}" if existing.path is not None else ""
        raise ConfigError(f"skillset {name!r} already exists{where} — edit or delete it first")
    path = target_file(scope=scope, file=file, cwd=root, home=home_dir)
    text = _read(path)
    data = _parse_text(text, path)
    if name in _tables(data, path):
        raise ConfigError(f"skillset {name!r} already exists in {path} — edit or delete it first")
    backends = _backends_for(data, effective, path)
    for entry in sources:
        _parsed(entry, f"skillset {name!r}", backends)
    children = _check_include_list(name, include, effective, root, home_dir)
    if sources:
        table["sources"] = [dict(entry) if isinstance(entry, Mapping) else entry for entry in sources]
    if children:
        table["include"] = children
    return _finish_change(path, text, _append_block(text, name, table), cwd=root, home=home_dir, before_ok=before_ok, dry_run=dry_run)


def edit_skillset(
    name: str,
    *,
    title: str | None = None,
    description: str | None = None,
    scope: str = "project",
    file: Path | None = None,
    dry_run: bool = False,
    cwd: Path | None = None,
    home: Path | None = None,
) -> Change:
    """Set a skillset's ``title``/``description``; an empty string removes the key."""
    _check_name(name)
    if title is None and description is None:
        raise ConfigError(f"skillset {name!r}: nothing to edit — pass a title and/or a description")
    for key, value in (("title", title), ("description", description)):
        if value is not None and not isinstance(value, str):
            raise ConfigError(f"skillset {name!r}: '{key}' must be a string")
    root, home_dir = _root(cwd), _home(home)
    path = target_file(scope=scope, file=file, cwd=root, home=home_dir, skillset=name)
    text, _data, table = _load_table(path, name)
    for key, value in (("title", title), ("description", description)):
        if value is None:
            continue
        if value.strip():
            table[key] = value
        else:
            table.pop(key, None)
    before_ok = _effective_state(root, home_dir)[1]
    return _finish_change(
        path,
        text,
        _replace_block(text, name, _render_table(name, table)),
        cwd=root,
        home=home_dir,
        before_ok=before_ok,
        dry_run=dry_run,
    )


def delete_skillset(
    name: str,
    *,
    scope: str = "project",
    file: Path | None = None,
    dry_run: bool = False,
    cwd: Path | None = None,
    home: Path | None = None,
) -> Change:
    """Remove a skillset's table from its winning file; the file goes too when it empties."""
    _check_name(name)
    root, home_dir = _root(cwd), _home(home)
    path = target_file(scope=scope, file=file, cwd=root, home=home_dir, skillset=name)
    text, _data, _table = _load_table(path, name)
    before_ok = _effective_state(root, home_dir)[1]
    return _finish_change(path, text, _replace_block(text, name, None), cwd=root, home=home_dir, before_ok=before_ok, dry_run=dry_run)


def add_source(
    name: str,
    source: SourceSpec,
    *,
    scope: str = "project",
    file: Path | None = None,
    dry_run: bool = False,
    cwd: Path | None = None,
    home: Path | None = None,
    all_: bool = False,
    ref: str | None = None,
    select: Sequence[str] = (),
    exclude: Sequence[str] = (),
    cache_root: Path | None = None,
    offline: bool = False,
) -> Change:
    """Append one source — or one source per discovered skill directory with ``all_`` — to a skillset."""
    _check_name(name)
    root, home_dir = _root(cwd), _home(home)
    path = target_file(scope=scope, file=file, cwd=root, home=home_dir, skillset=name)
    text, data, table = _load_table(path, name)
    effective, before_ok = _effective_state(root, home_dir)
    backends = _backends_for(data, effective, path)
    where = f"skillset {name!r}"
    if all_:
        if not isinstance(source, str):
            raise ConfigError("--all needs a repository path or locator string")
        base_spec = source_spec(source, ref=ref, select=select, exclude=exclude)
        parsed_base = _parsed(base_spec, where, backends)
        specs: Sequence[SourceSpec] = discover.repo_sources(
            parsed_base,
            cache_root=resolve_cache(cache_root),
            offline=is_offline(offline),
            base=path.parent,
            cwd=root,
        )
    else:
        specs = (source,)
    entries = _entries(table, "sources", path, name)
    seen = [_parsed(entry, where, backends) for entry in entries]
    for spec in specs:
        parsed = _parsed(spec, where, backends)
        if any(parsed == item for item in seen):
            raise ConfigError(f"{where} already has source {parsed.locator!r}")
        seen.append(parsed)
        entries.append(dict(spec) if isinstance(spec, Mapping) else spec)
    table["sources"] = entries
    return _finish_change(
        path,
        text,
        _replace_block(text, name, _render_table(name, table)),
        cwd=root,
        home=home_dir,
        before_ok=before_ok,
        dry_run=dry_run,
    )


def source_spec(
    source: str,
    *,
    ref: str | None = None,
    optional: bool = False,
    kind: str = "skills",
    select: Sequence[str] = (),
    exclude: Sequence[str] = (),
    omit: Sequence[str] = (),
    frontmatter: Mapping[str, Any] | None = None,
    frontmatter_remove: Sequence[str] = (),
    patches: Sequence[str] = (),
) -> SourceSpec:
    """One source entry from its parts: the string form, or a table when options are set."""
    if (
        ref is None
        and not optional
        and kind == "skills"
        and not select
        and not exclude
        and not omit
        and not frontmatter
        and not frontmatter_remove
        and not patches
    ):
        return source
    spec: dict[str, Any] = {"path": source}
    if ref is not None:
        spec["ref"] = ref
    if optional:
        spec["optional"] = True
    if kind != "skills":
        spec["kind"] = kind
    for key, value in (
        ("select", select),
        ("exclude", exclude),
        ("omit", omit),
        ("frontmatter_remove", frontmatter_remove),
        ("patches", patches),
    ):
        if value:
            spec[key] = list(value)
    if frontmatter:
        spec["frontmatter"] = dict(frontmatter)
    return spec


def remove_source(
    name: str,
    source: SourceSpec,
    *,
    scope: str = "project",
    file: Path | None = None,
    dry_run: bool = False,
    cwd: Path | None = None,
    home: Path | None = None,
) -> Change:
    """Remove the source matching ``source`` (by locator, ref and options) from a skillset."""
    _check_name(name)
    root, home_dir = _root(cwd), _home(home)
    path = target_file(scope=scope, file=file, cwd=root, home=home_dir, skillset=name)
    text, data, table = _load_table(path, name)
    effective, before_ok = _effective_state(root, home_dir)
    backends = _backends_for(data, effective, path)
    parsed = _parsed(source, f"skillset {name!r}", backends)
    entries = _entries(table, "sources", path, name)
    for index, entry in enumerate(entries):
        if _parsed(entry, f"skillset {name!r}", backends) == parsed:
            del entries[index]
            break
    else:
        raise ConfigError(f"skillset {name!r} has no source {parsed.locator!r}")
    _guard_not_empty(name, parsed.locator, "source", table, sources=entries)
    if entries:
        table["sources"] = entries
    else:
        table.pop("sources", None)
    return _finish_change(
        path,
        text,
        _replace_block(text, name, _render_table(name, table)),
        cwd=root,
        home=home_dir,
        before_ok=before_ok,
        dry_run=dry_run,
    )


def add_include(
    name: str,
    included: str,
    *,
    scope: str = "project",
    file: Path | None = None,
    dry_run: bool = False,
    cwd: Path | None = None,
    home: Path | None = None,
) -> Change:
    """Include another skillset in this one."""
    _check_name(name)
    _check_name(included)
    if included == name:
        raise ConfigError(f"skillset {name!r} cannot include itself")
    root, home_dir = _root(cwd), _home(home)
    path = target_file(scope=scope, file=file, cwd=root, home=home_dir, skillset=name)
    text, _data, table = _load_table(path, name)
    effective, before_ok = _effective_state(root, home_dir)
    children = _entries(table, "include", path, name)
    if included in children:
        raise ConfigError(f"skillset {name!r} already includes {included!r}")
    known = set(effective.skillsets) if effective is not None else _declared_names(root, home_dir)
    if included not in known:
        raise ConfigError(
            f"skillset {name!r} cannot include unknown skillset {included!r} — known: {', '.join(sorted(known)) or 'none'}",
        )
    children.append(included)
    table["include"] = children
    return _finish_change(
        path,
        text,
        _replace_block(text, name, _render_table(name, table)),
        cwd=root,
        home=home_dir,
        before_ok=before_ok,
        dry_run=dry_run,
    )


def remove_include(
    name: str,
    included: str,
    *,
    scope: str = "project",
    file: Path | None = None,
    dry_run: bool = False,
    cwd: Path | None = None,
    home: Path | None = None,
) -> Change:
    """Stop including a skillset in this one."""
    _check_name(name)
    _check_name(included)
    root, home_dir = _root(cwd), _home(home)
    path = target_file(scope=scope, file=file, cwd=root, home=home_dir, skillset=name)
    text, _data, table = _load_table(path, name)
    children = _entries(table, "include", path, name)
    if included not in children:
        raise ConfigError(f"skillset {name!r} does not include {included!r}")
    children.remove(included)
    _guard_not_empty(name, included, "include", table, include=children)
    if children:
        table["include"] = children
    else:
        table.pop("include", None)
    before_ok = _effective_state(root, home_dir)[1]
    return _finish_change(
        path,
        text,
        _replace_block(text, name, _render_table(name, table)),
        cwd=root,
        home=home_dir,
        before_ok=before_ok,
        dry_run=dry_run,
    )


def target_file(
    *,
    scope: str = "project",
    file: Path | None = None,
    cwd: Path | None = None,
    home: Path | None = None,
    skillset: str | None = None,
) -> Path:
    """The file a manage operation writes, without writing anything.

    An explicit ``file`` wins. For an existing skillset (``skillset`` given)
    that is the file holding its winning definition in ``scope``; for a new
    one it is the closest existing project file, the user layer's
    ``config.toml``, or — a project that declares nothing yet — its
    ``skillsets.local.toml``.
    """
    layer = _scope(scope)
    root, home_dir = _root(cwd), _home(home)
    if file is not None:
        chosen = Path(file).expanduser()
        return chosen if chosen.is_absolute() else root / chosen
    if skillset is not None:
        found = _find_file(skillset, _layer_files(layer, root, home_dir))
        if found is not None:
            return found
        other = "user" if layer == "project" else "project"
        if _find_file(skillset, _layer_files(other, root, home_dir)) is not None:
            raise ConfigError(
                f"skillset {skillset!r} is not defined in the {layer} scope — it is defined in the {other} scope; pass --scope {other}",
            )
        raise ConfigError(f"skillset {skillset!r} is not defined in the {layer} scope")
    if layer == "user":
        # writable_location only returns None without a home directory; _home() always supplies one.
        return cast(Path, declaration.HIERARCHY.writable_location("user", cwd=root, home=home_dir))
    existing = _layer_files("project", root, home_dir)
    return existing[0] if existing else root / "skillsets.local.toml"


def _root(cwd: Path | None) -> Path:
    return Path.cwd() if cwd is None else Path(cwd)


def _home(home: Path | None) -> Path:
    return Path.home() if home is None else Path(home)


def _scope(scope: str) -> str:
    normalized = scope.strip().lower() if isinstance(scope, str) else ""
    if normalized == "global":
        normalized = "user"
    if normalized not in SCOPES:
        raise ConfigError(f"unknown scope {scope!r} — use project or user")
    return normalized


def _layer_files(scope: str, root: Path, home: Path) -> list[Path]:
    """The existing files of one layer, closest first."""
    if scope == "project":
        return list(declaration.project_files(root, include_local=True))
    return [location.path for location in declaration.HIERARCHY.locations(cwd=root, home=home) if location.scope == "user" and location.path.is_file()]


def _find_file(name: str, files: Sequence[Path]) -> Path | None:
    """The first file, closest first, whose skillsets table names ``name``."""
    for path in files:
        if name in _tables(_parse_text(_read(path), path), path):
            return path
    return None


def _effective_state(root: Path, home: Path) -> tuple[Config | None, bool]:
    """The merged configuration, and whether it loads at all right now."""
    files = declaration.scope_files(root, home)
    if not files:
        return None, True
    try:
        return load_config(files), True
    except SkillsetsError:
        return None, False


def _backends_for(data: Mapping[str, Any], effective: Config | None, path: Path) -> dict[str, Backend]:
    """Built-ins, then the merged configuration's, then this file's own custom backends."""
    backends: dict[str, Backend] = dict(BUILTIN_BACKENDS)
    if effective is not None:
        for backend_name, backend in effective.backends.items():
            if backend_name not in BUILTIN_BACKENDS:
                backends[backend_name] = backend
    raw = data.get("backends")
    if isinstance(raw, Mapping):
        for backend_name, body in raw.items():
            if str(backend_name) not in BUILTIN_BACKENDS and isinstance(body, Mapping):
                backends[str(backend_name)] = validate_backend(str(backend_name), body, f"{path}: backend {backend_name!r}")
    return backends


def _parsed(spec: SourceSpec, where: str, backends: Mapping[str, Backend]) -> SkillSource:
    return parse_source(spec, where=where, backends=backends)


def _check_include_list(
    name: str,
    include: Sequence[str],
    effective: Config | None,
    root: Path,
    home: Path,
) -> list[str]:
    """Validate a new skillset's includes: real names, no repeats, no self-reference."""
    children: list[str] = []
    for included in include:
        _check_name(included)
        if included == name:
            raise ConfigError(f"skillset {name!r} cannot include itself")
        if included in children:
            raise ConfigError(f"skillset {name!r} includes {included!r} twice")
        children.append(included)
    if children:
        known = set(effective.skillsets) if effective is not None else _declared_names(root, home)
        for included in children:
            if included not in known:
                raise ConfigError(
                    f"skillset {name!r} includes unknown skillset(s) {included} — known: {', '.join(sorted(known)) or 'none'}",
                )
    return children


def _check_name(name: str) -> None:
    if not isinstance(name, str) or not name.strip() or "\n" in name or "\r" in name:
        raise ConfigError("a skillset name must be a non-empty string without line breaks")


def _declared_names(root: Path, home: Path) -> set[str]:
    """Every skillset name any discovered file declares, broken files skipped."""
    names: set[str] = set()
    for path in declaration.scope_files(root, home):
        try:
            names.update(_tables(_parse_text(_read(path), path), path))
        except ConfigError:
            continue
    return names


def _guard_not_empty(
    name: str,
    removed: str,
    what: str,
    table: Mapping[str, Any],
    *,
    sources: Sequence[Any] | None = None,
    include: Sequence[Any] | None = None,
) -> None:
    """Refuse a removal that would leave a skillset with neither sources nor include."""
    remaining_sources = table.get("sources") if sources is None else sources
    remaining_include = table.get("include") if include is None else include
    if not remaining_sources and not remaining_include:
        raise ConfigError(
            f"removing {what} {removed!r} would leave skillset {name!r} with neither sources nor include — delete the skillset instead",
        )


def _entries(table: Mapping[str, Any], key: str, path: Path, name: str) -> list[Any]:
    """One list-valued key of a table, copied; a present non-list is refused."""
    value = table.get(key)
    if value is None:
        return []
    if not isinstance(value, list):
        raise ConfigError(f"{path}: skillset {name!r} '{key}' must be a list")
    return list(value)


def _load_table(path: Path, name: str) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """A file's text, its parsed data, and one skillset's table as a mutable copy."""
    text = _read(path)
    data = _parse_text(text, path)
    table = _tables(data, path).get(name)
    if table is None:
        raise ConfigError(f"skillset {name!r} is not defined in {path}")
    if not isinstance(table, Mapping):
        raise ConfigError(f"{path}: skillset {name!r} must be a table")
    return text, data, dict(table)


def _tables(data: Mapping[str, Any], path: Path) -> Mapping[str, Any]:
    skillsets = data.get("skillsets")
    if skillsets is None:
        return {}
    if not isinstance(skillsets, Mapping):
        raise ConfigError(f"{path}: [skillsets] must be a table")
    return skillsets


def _replace_block(text: str, name: str, block: list[str] | None) -> str:
    """``text`` with one table replaced by ``block`` (or removed, when ``None``)."""
    lines = text.splitlines()
    start, end = _block_span(lines, name)
    before = _rstrip_blank(lines[:start])
    after = _lstrip_blank(lines[end:])
    joined: list[str] = [*before]
    if before and (block or after):
        joined.append("")
    if block:
        joined.extend(block)
        if after:
            joined.append("")
    joined.extend(after)
    return "\n".join(joined) + "\n" if joined else ""


def _block_span(lines: Sequence[str], name: str) -> tuple[int, int]:
    """The lines of one skillset's table: its header to the next header or EOF."""
    start = next(index for index, line in enumerate(lines) if _header_name(line) == name)
    end = next(
        (index for index in range(start + 1, len(lines)) if lines[index].lstrip().startswith("[")),
        len(lines),
    )
    return start, end


def _header_name(line: str) -> str | None:
    """The skillset a header line declares, or ``None`` for any other line."""
    match = _HEADER.match(line)
    if match is None:
        return None
    quoted, bare = match.groups()
    return json.loads(f'"{quoted}"') if quoted is not None else bare


def _append_block(text: str, name: str, table: Mapping[str, Any]) -> str:
    """``text`` with a new table at the end."""
    lines = _rstrip_blank(text.splitlines())
    if lines:
        lines.append("")
    lines.extend(_render_table(name, table))
    return "\n".join(lines) + "\n"


def _rstrip_blank(lines: Sequence[str]) -> list[str]:
    trimmed = list(lines)
    while trimmed and not trimmed[-1].strip():
        trimmed.pop()
    return trimmed


def _lstrip_blank(lines: Sequence[str]) -> list[str]:
    trimmed = list(lines)
    while trimmed and not trimmed[0].strip():
        trimmed.pop(0)
    return trimmed


def _render_table(name: str, table: Mapping[str, Any]) -> list[str]:
    """One ``[skillsets.<name>]`` table, keys in declaration order."""
    lines = [f"[skillsets.{json.dumps(name, ensure_ascii=False)}]"]
    for key in (*_TABLE_KEYS, *sorted(set(table) - set(_TABLE_KEYS))):
        if key not in table:
            continue
        value = table[key]
        if key == "sources" and isinstance(value, list):
            lines.append("sources = [")
            lines.extend(f"  {_render_entry(entry)}," for entry in value)
            lines.append("]")
        else:
            lines.append(f"{key} = {_render_value(value)}")
    return lines


def _render_entry(entry: Any) -> str:
    if isinstance(entry, Mapping):
        ordered = {key: entry[key] for key in _SOURCE_KEYS if key in entry}
        for key in sorted(set(entry) - set(_SOURCE_KEYS)):
            ordered[key] = entry[key]
        return _render_value(ordered)
    return _render_value(entry)


def _render_value(value: Any) -> str:
    """A TOML literal for the values a skillset table holds."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, Sequence):
        return "[" + ", ".join(_render_value(item) for item in value) + "]"
    if isinstance(value, Mapping):
        return "{ " + ", ".join(f"{_render_key(key)} = {_render_value(item)}" for key, item in value.items()) + " }"
    raise ConfigError(f"cannot render TOML value {value!r}")


def _render_key(key: Any) -> str:
    if isinstance(key, str) and _BARE_KEY.fullmatch(key):
        return key
    return json.dumps(str(key), ensure_ascii=False)


def _finish_change(
    path: Path,
    before: str,
    after: str,
    *,
    cwd: Path,
    home: Path,
    before_ok: bool,
    dry_run: bool,
) -> Change:
    """Validate and (unless ``dry_run``) write one change, returning it."""
    if dry_run:
        _validate_candidate(path, after, cwd=cwd, home=home, before_ok=before_ok)
    else:
        _write_validated(path, after, cwd=cwd, home=home, before_ok=before_ok)
    return Change(path=path, before=before, after=after)


def _write_validated(path: Path, new_text: str, *, cwd: Path, home: Path, before_ok: bool) -> None:
    """Write ``new_text`` to ``path`` (unlinking it when empty), after validating the result.

    Validation loads the merged discovered configuration with the candidate
    text in ``path``'s place, so includes that cross files are judged as they
    will be read. When the configuration was already broken before the change,
    only the written file's own TOML and top-level keys are judged — a
    pre-existing break elsewhere must not veto an unrelated edit.
    """
    _validate_candidate(path, new_text, cwd=cwd, home=home, before_ok=before_ok)
    path.parent.mkdir(parents=True, exist_ok=True)
    if new_text:
        path.write_text(new_text, encoding="utf-8", newline="\n")
    elif path.is_file():
        path.unlink()


def _validate_candidate(path: Path, new_text: str, *, cwd: Path, home: Path, before_ok: bool) -> None:
    """Refuse a candidate text that would not load, without touching ``path``."""
    _parse_text(new_text, path)
    if not before_ok:
        return
    target = path.resolve()
    files = [candidate for candidate in declaration.scope_files(cwd, home) if candidate.is_file()]
    included = any(candidate.resolve() == target for candidate in files)
    if not new_text and not included:
        return
    created: list[Path] = []
    temporary: Path | None = None
    try:
        if new_text:
            temporary = _temporary_candidate(path, created)
            temporary.write_text(new_text, encoding="utf-8", newline="\n")
            if included:
                files = [temporary if candidate.resolve() == target else candidate for candidate in files]
            else:
                files.append(temporary)
        else:
            files = [candidate for candidate in files if candidate.resolve() != target]
        if not files:
            return
        try:
            load_config(files)
        except SkillsetsError as exc:
            raise ConfigError(f"{path}: resulting configuration is invalid — change rolled back: {exc}") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        for directory in reversed(created):
            directory.rmdir()


def _temporary_candidate(path: Path, created: list[Path]) -> Path:
    """An empty temp file beside ``path`` so relative sources resolve identically."""
    missing: list[Path] = []
    parent = path.parent
    while not parent.exists() and parent != parent.parent:
        missing.append(parent)
        parent = parent.parent
    for directory in reversed(missing):
        directory.mkdir()
        created.append(directory)
    descriptor, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".toml")
    os.close(descriptor)
    return Path(name)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def _parse_text(text: str, path: Path) -> dict[str, Any]:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: {exc}") from exc
    unknown = set(data) - {"skillsets", "backends"}
    if unknown:
        raise ConfigError(f"{path}: unknown key(s): {', '.join(sorted(unknown))} — expected: backends, skillsets")
    return data
