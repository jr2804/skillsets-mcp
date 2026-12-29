"""Install a skillset configuration from a repository.

A repository that wants to be installable declares its skillsets in one of the
spellings `skillsets-mcp` reads — `pyproject.toml`'s `[tool.skillsets] configs`,
`skillsets.toml`, a `skillsets/` directory, `.config/skillsets.toml` or the
`.config/skillsets/` tree. `skillsets_mcp.declaration` resolves them, in one
order that plain discovery uses as well, so a repository sees one configuration
of itself.

`install` reads those files, renders the selected skillsets into one
self-contained file with every source pinned, and writes it to the discovery
directory — so a user never has to edit TOML by hand.

Machine-local variants are never read: `name.local.toml`, `.name.toml` and
`.name.local.toml` are one machine's overrides, not part of what a repository publishes.
The three spellings are the hierarchy's own, so `declaration.is_local` is the only place
that knows them.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import stat
import tempfile
import tomllib
from collections.abc import Callable, Mapping
from contextlib import chdir
from dataclasses import dataclass
from pathlib import Path

from skillsets_mcp import declaration, discover, git
from skillsets_mcp.catalog import expand_skillsets, resolve_skillset
from skillsets_mcp.config import Config, Skillset, load_config
from skillsets_mcp.errors import CatalogError, ConfigError, SkillsetsError
from skillsets_mcp.sources import Backend, GitSource, LocalSource, SkillSource, conventional_root, has_shaping, parse_source

MARKER = "# Installed by skillsets-mcp"
#: The repository label in a marker line, e.g. `acme/lib` from "from acme/lib@abc123.".
_HEADER_OWNER = re.compile(r"^# Installed by skillsets-mcp from (.+?)(?:@| \(unpinned\))")
PIN_COMMENT = "# Pinned to commits on purpose: a tag can be re-pointed, a commit cannot."
#: The spellings a project may use to declare its skillsets, in the order they are read.
CONFIG_FILES = declaration.SPELLINGS
_UNSAFE = re.compile(r"[^A-Za-z0-9_-]+")
_NAMESPACE = re.compile(r"^[A-Za-z0-9._-]+$")
_LOCAL_URL = re.compile(r"^file://", re.IGNORECASE)
#: A quoted string in a rendered file; source locators are the ones carrying `@` or `/`.
_QUOTED = re.compile(r'"([^"\n]*)"')


_BARE_KEY = re.compile(r"^[A-Za-z0-9_-]+$")
#: A rendered table: its name plus the lines that declare it.
Block = tuple[str, list[str]]


@dataclass(frozen=True)
class Probe:
    """A repository that was inspected for a configuration."""

    root: Path
    owner: str | None
    name: str
    url: str | None
    commit: str | None
    config_files: tuple[Path, ...]
    config: Config
    #: The temporary checkout this probe was cloned into, when it came from a URL.
    #: Whoever finishes with the probe removes it; a local path has none.
    temporary: Path | None = None

    @property
    def label(self) -> str:
        return f"{self.owner}/{self.name}" if self.owner else self.name


def install(
    repo: str,
    *,
    to: Path | None = None,
    pin: str = "commit",
    ref: str | None = None,
    force: bool = False,
    skillset: str | None = None,
    namespace: str | None = None,
    fallback: bool = False,
) -> tuple[Path, tuple[str, ...], bool, bool]:
    """Install the configuration of ``repo``; return the target, names, change and re-pin.

    The target is the single file ``~/.config/skillsets/conf.d/<owner>-<repo>.toml``
    (or ``to``), and a marked file is APPEND-MERGED, never re-rendered wholesale: it
    keeps every ``[skillsets.*]`` table it already declares, hand
    edits included, and only the tables the new selection adds are appended. Two
    ``install --skillset`` runs therefore accumulate instead of replacing each other.
    A table the file already declares is skipped only when the file's marker names the
    same repository: another repository's ``[skillsets.all]`` would otherwise vanish
    silently, so that collision is a ``ConfigError`` naming both sides — install it
    with ``--namespace`` to keep both, or pass ``--force`` to replace the file.
    ``force`` rewrites from scratch and is also what lets ``install`` replace a file
    it did not create.

    ``to`` is a directory when it exists as one or when it does not end in ``.toml``
    — the file is then ``<to>/<owner>-<repo>.toml`` and the directory is created —
    and otherwise it is the file to write.

    The default pin is the commit, deliberately diverging from issue #1's proposal of
    a tag: a tag can be moved or re-pointed, so re-running ``install`` would silently
    change what a repository serves, while a commit id keeps the installed
    configuration stable. ``--pin tag`` records a readable but movable pin, ``--pin
    none`` a floating one.

    ``namespace`` replaces the ``<owner>-<repo>-`` prefix every written name carries,
    while the pinned locators keep naming the repository they really come from. A
    namespaced install is therefore a distinct set of tables, so it is added next to
    an unprefixed one instead of replacing it.

    The fourth element says whether an existing same-repository file had its pins moved
    to the checkout just read, so a moved checkout is visible instead of "unchanged".
    """
    if _LOCAL_URL.match(repo):
        # A ``file://`` URL clones like any other repository, but its identity then reads as
        # owner ``file`` / ``tmp``/..., so every source inside it is rendered as an
        # ``owner/repo`` locator for a repository that does not exist and the written file
        # cannot be resolved. The directory form keeps those sources as local paths.
        raise ConfigError(f"install needs a repository, not the local path {repo!r} — pass the directory itself")
    found = probe(repo, ref=ref, fallback=fallback)
    try:
        return _install_into(found, to=to, pin=pin, ref=ref, force=force, skillset=skillset, namespace=namespace)
    finally:
        _discard(found)


def _install_into(
    found: Probe,
    *,
    to: Path | None,
    pin: str,
    ref: str | None,
    force: bool,
    skillset: str | None,
    namespace: str | None,
) -> tuple[Path, tuple[str, ...], bool, bool]:
    """Write the selected skillsets of ``found``; the caller owns ``found``.

    Returns the target, the written skillset names, whether the file changed and whether
    an existing file kept its tables while its pin was replaced.
    """
    checked = _namespace(namespace)
    selected = (found.config.select(skillset),) if skillset is not None else tuple(found.config.skillsets.values())
    target = _target(found, to)
    pinned = _pin(found, pin=pin, ref=ref)
    blocks = _blocks(found, selected, pinned=pinned, namespace=checked)
    names = tuple(name for name, _ in blocks)
    text = _join(_header(found, pinned, mode=pin), blocks)
    if target.exists():
        existing = target.read_text(encoding="utf-8")
        if existing == text:
            return target, names, False, False
        if not existing.startswith(MARKER):
            if not force:
                raise ConfigError(f"{target} exists and was not installed by skillsets-mcp — pass --force")
        elif not force:
            kept = _merged(existing, blocks, target=target, found=found)
            moved = False
            if _owner(kept) == found.label:
                # The tables of one repository stay, the pin they were installed at does
                # not: re-installing after moving the checkout re-pins instead of
                # reporting 'unchanged', which would leave a stale commit behind.
                kept, moved = _repin(kept, text)
            if kept == existing:
                return target, names, False, False
            target.write_text(kept, encoding="utf-8", newline="\n")
            return target, names, True, moved
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8", newline="\n")
    return target, names, True, False


def probe(repo: str, *, ref: str | None = None, fallback: bool = False) -> Probe:
    """Find and load the configuration a repository advertises.

    A probe built from a URL owns a temporary checkout; hand it to :func:`install` or
    :func:`describe`, which remove it, or call :func:`_discard` yourself. A probe of a
    local ``repo`` path only borrows it and never removes anything.
    """
    local = Path(repo).expanduser()
    if local.is_dir():
        root = local.resolve()
        try:
            url = git.origin(root)
            commit = git.head(root)
        except git.GitError as exc:
            raise ConfigError(f"{root} is not a git checkout — install needs one: {exc}") from exc
        owner, name = _identity(url, root) if url is not None else (None, root.name)
        return _load(root, owner, name, url, commit, fallback=fallback)
    source = parse_source(repo, where="install", default_kind="skillsets")
    if not isinstance(source, GitSource):
        raise ConfigError(f"install needs a repository, not the local path {repo!r}")
    if ref is not None and source.ref is not None:
        raise ConfigError(f"{repo!r} names a ref twice")
    clone = _clone(source.url, ref if ref is not None else source.ref)
    try:
        owner, name = _identity(source.url, clone)
        return _load(clone, owner, name, source.url, git.head(clone), temporary=clone.parent, fallback=fallback)
    except Exception:
        _remove(clone.parent)
        raise


def describe(found: Probe, *, cache_root: Path) -> list[str]:
    """One line per declared skillset, for ``install --list``.

    Reads the probe's checkout and then discards it, so a listed remote repository
    leaves nothing behind. A skillset that does not resolve is listed with the reason
    instead of being hidden, and the reason is the resolver's own message: a duplicate
    skill name or an escaping source is not a missing ``sync``, and reporting it as one
    would send the reader after the wrong problem.
    """
    lines: list[str] = []
    try:
        installable(found)
        with chdir(found.root):
            for item in found.config.skillsets.values():
                title = item.title or item.name
                expanded = expand_skillsets(found.config.skillsets, [item.name])
                try:
                    count = f"{len(resolve_skillset(found.config, cache_root, item.name).skills)} skills"
                except SkillsetsError as exc:
                    lines.append(f"{item.name} — {title} ({len(expanded)} skillset(s), {exc})")
                    continue
                lines.append(f"{item.name} — {title} ({count}, {len(expanded)} skillset(s))")
    finally:
        _discard(found)
    return lines


def installable(found: Probe) -> None:
    """Raise when ``install`` would refuse the repository, without writing anything.

    Listing a repository that ``install`` rejects — an escaping local source, a
    ``file://`` URL — would report it as usable, so both ``install --list`` forms
    render the tables first and fail here instead.
    """
    _blocks(found, tuple(found.config.skillsets.values()), pinned=None)


def render(
    found: Probe,
    selected: tuple[Skillset, ...],
    *,
    pin: str,
    ref: str | None = None,
    namespace: str | None = None,
) -> str:
    """Render the selected skillsets as one self-contained TOML file.

    ``namespace`` replaces the ``<owner>-<repo>-`` prefix every written name carries;
    the pinned locators still name ``found``'s repository, so they stay truthful.
    """
    pinned = _pin(found, pin=pin, ref=ref)
    checked = _namespace(namespace)
    return _join(_header(found, pinned, mode=pin), _blocks(found, selected, pinned=pinned, namespace=checked))


def _namespace(namespace: str | None) -> str | None:
    """Validate ``namespace``: it becomes a TOML key and the prefix of every written name."""
    if namespace is None:
        return None
    if not _NAMESPACE.match(namespace):
        raise CatalogError(f"invalid namespace {namespace!r} — use a non-empty name of letters, digits, '.', '_' or '-'")
    return namespace


def _header(found: Probe, pinned: str | None, *, mode: str) -> list[str]:
    """The comment block at the top of an installed file, describing the pin really written."""
    where = f"{found.label}@{pinned}" if pinned is not None else f"{found.label} (unpinned)"
    lines = [f"{MARKER} from {where}."]
    if mode == "commit":
        lines.append(PIN_COMMENT)
    lines.append("# Remove this file, or run install --force, to replace it.")
    lines.append("")
    return lines


def _blocks(
    found: Probe,
    selected: tuple[Skillset, ...],
    *,
    pinned: str | None,
    namespace: str | None = None,
) -> list[Block]:
    """Every table the selection needs: the closure of each selected skillset, each once."""
    prefix = _prefix(found, namespace)
    ordered: list[Skillset] = []
    seen: set[str] = set()
    for item in selected:
        for skillset in expand_skillsets(found.config.skillsets, [item.name]):
            if skillset.name not in seen:
                seen.add(skillset.name)
                ordered.append(skillset)
    return [(prefix + item.name, _render_skillset(item, prefix=prefix, found=found, pin=pinned)) for item in ordered]


def _join(header: list[str], blocks: list[Block]) -> str:
    lines = list(header)
    for _, body in blocks:
        lines.extend(body)
    return "\n".join(lines) + "\n"


def _merged(existing: str, blocks: list[Block], *, target: Path, found: Probe) -> str:
    """``existing`` plus only the tables it does not declare yet, everything else untouched.

    A key the file already carries is skipped, which is what makes appending a second
    skillset idempotent and what keeps hand edits — a retitled skillset stays retitled.
    That skip is only safe while the file still says what this repository says: a skillset
    whose sources were changed would be kept while the header claimed a pin those sources
    do not back, so such a table is refused instead. A file written by another repository
    is refused too, whether or not it has anything to append.
    """
    declared = _declared(existing, target=target)
    reused = [name for name, body in blocks if name in declared and _diverged(existing, name, body, target=target)]
    if reused:
        raise ConfigError(
            f"{target} already declares skillset {reused[0]!r} with different sources — "
            "install with --namespace <name> to keep both, or --force to replace the file",
        )
    owner = _owner(existing)
    kept = [name for name, _ in blocks if name in declared]
    if kept and owner != found.label:
        origin = f"was installed from {owner!r}, which" if owner else "does not name the repository it came from and"
        raise ConfigError(
            f"{target} {origin} already declares skillset {kept[0]!r} — install with --namespace <name> to keep both, or --force to replace the file"
        )
    additions = [body for name, body in blocks if name not in declared]
    if not additions:
        return existing
    lines = existing.splitlines()
    for body in additions:
        lines.append("")
        lines.extend(body)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines) + "\n"


def _repin(existing: str, fresh: str) -> tuple[str, bool]:
    """``existing`` with every pin the fresh render names replaced, and nothing else touched.

    Only called when both files came from the same repository, so a locator that appears
    in both is the same source and the fresh pin is the one that applies. A locator that
    only ``existing`` names — a table from an earlier --skillset run, a hand edit — keeps
    its own pin, and so does everything that is not a pin. The second element says
    whether any pin was actually replaced.
    """
    wanted: dict[str, str | None] = dict(_pins(fresh))
    for quoted in _locators(fresh):
        if "@" not in quoted:
            wanted.setdefault(quoted, None)
    text = existing
    moved = False
    for locator, old in _pins(existing):
        if locator not in wanted:
            continue
        new = wanted[locator]
        if new == old:
            continue
        before = json.dumps(f"{locator}@{old}")
        text = text.replace(before, json.dumps(f"{locator}@{new}" if new else locator))
        moved = True
    header = next(line for line in fresh.splitlines() if line.startswith(MARKER))
    lines = text.splitlines()
    if lines and lines[0].startswith(MARKER):
        lines[0] = header
    return "\n".join(lines) + "\n", moved


def _pins(text: str) -> tuple[tuple[str, str], ...]:
    """The ``(locator, pin)`` pairs a rendered or installed file names, in file order."""
    pairs = (quoted.rsplit("@", 1) for quoted in _QUOTED.findall(text) if "@" in quoted)
    return tuple((locator, pin) for locator, pin in pairs if not _is_reference(locator))


def _locators(text: str) -> tuple[str, ...]:
    """Every quote in ``text`` that names a source location rather than a skillset or a name."""
    return tuple(quoted for quoted in _QUOTED.findall(text) if not _is_reference(quoted))


def _is_reference(value: str) -> bool:
    """Whether a quoted value is a skillset or ref name rather than a source."""
    return "@" not in value and "/" not in value


def _owner(text: str) -> str | None:
    """The repository label an installed file names in its first line, if any."""
    first = text.splitlines()[0] if text else ""
    match = _HEADER_OWNER.match(first)
    return match.group(1) if match else None


def _diverged(existing: str, name: str, body: list[str], *, target: Path) -> bool:
    """Whether a skillset already in ``existing`` names different sources than the fresh render.

    Compared by pin-stripped locator and include list only: a pin that moved is what
    :func:`_repin` fixes, and a hand-retitled skillset is an edit to keep. A skillset
    whose sources point somewhere else would leave the file keeping a header pinning a
    commit those sources do not come from, so it is refused instead.
    """
    current = _table(existing, name, target=target)
    rendered: dict[str, object] = _table("\n".join(body), name, target=target)
    return _locators_of(current) != _locators_of(rendered) or _children_of(current) != _children_of(rendered)


def _children_of(skillset: dict[str, object]) -> tuple[str, ...]:
    """A skillset's ``include`` list as a tuple, empty when it names no children."""
    children = skillset.get("include")
    return tuple(str(child) for child in children) if isinstance(children, list) else ()


def _table(text: str, name: str, *, target: Path) -> dict[str, object]:
    """The ``[skillsets."<name>"]`` table of an installed file, or an empty one."""
    found = _parsed(text, target=target).get("skillsets")
    table = found.get(name) if isinstance(found, dict) else None
    return table if isinstance(table, dict) else {}


def _locators_of(skillset: dict[str, object]) -> set[str]:
    """A skillset's source locators, ignoring the pin each one was written at."""
    sources = skillset.get("sources")
    entries = sources if isinstance(sources, list) else []
    return {_source_signature(entry) for entry in entries}


def _source_signature(entry: object) -> str:
    if isinstance(entry, dict):
        normalized = {key: value for key, value in entry.items() if key != "path"}
        normalized["path"] = _without_pin(str(entry.get("path", "")))
        return json.dumps(normalized, sort_keys=True)
    return _without_pin(str(entry))


def _without_pin(entry: str) -> str:
    """``label/subdir@pin`` without the pin; a path containing ``@`` keeps it, no pin there."""
    head, _, tail = entry.rpartition("@")
    return head if tail and "/" not in tail else entry


def _declared(text: str, *, target: Path) -> set[str]:
    """The skillset names an existing installed file already carries."""
    skillsets = _parsed(text, target=target).get("skillsets")
    return {str(name) for name in skillsets} if isinstance(skillsets, dict) else set()


def _parsed(text: str, *, target: Path) -> dict[str, object]:
    """An installed file parsed, with the one error a hand-broken file can raise."""
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{target} is not valid TOML — pass --force to replace it: {exc}") from exc


def _load(
    root: Path,
    owner: str | None,
    name: str,
    url: str | None,
    commit: str | None,
    *,
    temporary: Path | None = None,
    fallback: bool = False,
) -> Probe:
    files = _probe_files(root)
    if not files:
        if not fallback:
            expected = ", ".join(CONFIG_FILES)
            raise ConfigError(f"{root} does not advertise a skillsets configuration — looked for {expected}")
        directories = discover.search_skills(root)
        if not directories:
            expected = ", ".join(CONFIG_FILES)
            raise ConfigError(f"{root} does not advertise a skillsets configuration and has no discoverable skills — looked for {expected}")
        sources = []
        for directory in directories:
            relative = directory.relative_to(root).as_posix() or "."
            sources.append(LocalSource(locator=relative, path=Path(relative), kind="skills"))
        synthetic = Skillset(name=name, sources=tuple(sources), title=name, base=root)
        return Probe(
            root=root,
            owner=owner,
            name=name,
            url=url,
            commit=commit,
            config_files=(),
            config=Config(skillsets={name: synthetic}, files=()),
            temporary=temporary,
        )
    with chdir(root):
        config = load_config(files)
    return Probe(
        root=root,
        owner=owner,
        name=name,
        url=url,
        commit=commit,
        config_files=files,
        config=config,
        temporary=temporary,
    )


def _probe_files(root: Path) -> tuple[Path, ...]:
    """The files a checkout declares its skillsets in.

    The same resolution plain discovery uses, minus the machine-local variants:
    installing one would publish an author's overrides.
    """
    return declaration.project_files(root, include_local=False)


def _render_skillset(item: Skillset, *, prefix: str, found: Probe, pin: str | None) -> list[str]:
    """One ``[skillsets."<prefix><name>"]`` table, with every locator pinned."""
    body = [f"[skillsets.{json.dumps(prefix + item.name)}]"]
    if item.title:
        body.append(f"title = {json.dumps(item.title)}")
    if item.description:
        body.append(f"description = {json.dumps(item.description)}")
    if item.sources:
        sources = ", ".join(_render_source(source, found=found, pin=pin, base=item.base) for source in item.sources)
        body.append(f"sources = [{sources}]")
    if item.include:
        children = ", ".join(json.dumps(prefix + child) for child in item.include)
        body.append(f"include = [{children}]")
    body.append("")
    return body


def _render_source(source: SkillSource, *, found: Probe, pin: str | None, base: Path | None = None) -> str:
    if source.patches:
        raise ConfigError(f"source {source.locator!r} uses --patch, which install cannot carry — declare the source in a local configuration instead")
    if isinstance(source, GitSource):
        if _LOCAL_URL.match(source.url):
            raise ConfigError(f"source {source.locator!r} is a local path, not a repository — an installable configuration may only use paths inside it")
        if found.url is not None and _same_repo(source.url, found.url):
            location = _same_repo_location(source, found=found, pin=pin)
            return _source_entry(source, location, ref=None)
        return _foreign_git(source)
    anchor = base if base is not None else found.root
    resolved = source.path if source.path.is_absolute() else (anchor / source.path)
    resolved = resolved.resolve()
    if not resolved.is_relative_to(found.root.resolve()):
        raise ConfigError(f"source {source.locator!r} is outside the repository — an installable configuration may only use paths inside it")
    if found.url is None:
        return _source_entry(source, resolved.as_posix(), ref=None)
    location = _local_repo_location(source, resolved, found=found, pin=pin)
    return _source_entry(source, location, ref=None)


def _foreign_git(source: GitSource) -> str:
    if source.backend is not None and source.repo_path is not None:
        location = _backend_location(source.backend, source.repo_path, source.subdir, source.from_root)
        if source.ref is not None:
            return _source_entry(source, location, ref=source.ref)
        return _source_entry(source, location, ref=None)
    if source.subdir is not None and source.ref is not None:
        location = f"{source.url}/tree/{source.ref}/{source.subdir}"
        return _source_entry(source, location, ref=None)
    if source.ref is not None:
        return _source_entry(source, source.url, ref=source.ref)
    if source.optional or source.kind != "skills" or source.select or source.exclude or has_shaping(source):
        return _source_entry(source, source.url, ref=None)
    return json.dumps(source.locator)


def _source_entry(source: SkillSource, location: str, *, ref: str | None) -> str:
    """A string locator when it carries no options, otherwise an inline table."""
    extras = source.optional or source.kind != "skills" or bool(source.select) or bool(source.exclude) or has_shaping(source)
    if not extras and ref is None:
        return json.dumps(location)
    table: dict[str, object] = {"path": location}
    if ref is not None:
        table["ref"] = ref
    if source.optional:
        table["optional"] = True
    if source.kind != "skills":
        table["kind"] = source.kind
    if source.select:
        table["select"] = _patterns(source.select)
    if source.exclude:
        table["exclude"] = _patterns(source.exclude)
    if source.omit:
        table["omit"] = _patterns(source.omit)
    if source.frontmatter:
        table["frontmatter"] = source.frontmatter
    if source.frontmatter_remove:
        table["frontmatter_remove"] = _patterns(source.frontmatter_remove)
    return "{ " + ", ".join(f"{key} = {_toml_value(value)}" for key, value in table.items()) + " }"


def _toml_value(value: object) -> str:
    """A value rendered as TOML, inline tables included."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return _toml_float(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    if isinstance(value, Mapping):
        entries = ", ".join(f"{_toml_key(str(key))} = {_toml_value(item)}" for key, item in value.items())
        return "{ " + entries + " }"
    raise ConfigError(f"cannot render {value!r} in TOML")


def _toml_key(key: str) -> str:
    return key if _BARE_KEY.match(key) else json.dumps(key)


def _toml_float(value: float) -> str:
    if math.isnan(value):
        return "nan"
    if math.isinf(value):
        return "inf" if value > 0 else "-inf"
    return repr(value)


def _patterns(values: tuple[str, ...]) -> str | list[str]:
    return values[0] if len(values) == 1 else list(values)


def _same_repo_location(source: GitSource, *, found: Probe, pin: str | None) -> str:
    if source.backend is not None and source.repo_path is not None:
        location = _backend_location(source.backend, source.repo_path, source.subdir, source.from_root)
        return f"{location}@{pin}" if pin else location
    located = _backend_for_url(found.url, found.config.backends)
    if located is not None:
        backend, repo = located
        location = _backend_location(backend, repo, source.subdir, source.from_root)
        return f"{location}@{pin}" if pin else location
    if source.subdir is not None and pin is not None:
        return f"{source.url}/tree/{pin}/{source.subdir}"
    if pin is not None:
        return f"{source.url}@{pin}"
    return source.url


def _local_repo_location(source: LocalSource, resolved: Path, *, found: Probe, pin: str | None) -> str:
    relative = resolved.relative_to(found.root.resolve()).as_posix()
    if relative == ".":
        subdir, from_root = None, False
    else:
        root = conventional_root(source.kind)
        prefix = f"{root}/"
        if (found.root / root).is_dir() and relative.startswith(prefix):
            subdir, from_root = relative[len(prefix) :], False
        elif relative == root and (found.root / root).is_dir():
            subdir, from_root = None, False
        else:
            subdir, from_root = relative, True
    located = _backend_for_url(found.url, found.config.backends)
    if located is not None:
        backend, repo = located
        location = _backend_location(backend, repo, subdir, from_root)
        return f"{location}@{pin}" if pin else location
    if subdir is not None and pin is not None:
        return f"{found.url}/tree/{pin}/{subdir}"
    if pin is not None:
        return f"{found.url}@{pin}"
    return str(found.url)


def _backend_location(backend: str, repo: str, subdir: str | None, from_root: bool) -> str:
    location = f"{backend}:{repo}"
    if subdir is not None:
        location += ("//" if from_root else "/") + subdir
    return location


def _backend_for_url(url: str | None, backends: Mapping[str, Backend]) -> tuple[str, str] | None:
    if url is None:
        return None
    for backend in backends.values():
        prefix, _, suffix = backend.url.partition("{repo}")
        if prefix and url.startswith(prefix) and url.endswith(suffix):
            repo = url[len(prefix) : len(url) - len(suffix) if suffix else None]
            if repo:
                return backend.name, repo
    return None


def _pin(found: Probe, *, pin: str, ref: str | None) -> str | None:
    if pin == "none":
        return None
    if pin == "tag":
        try:
            tag = git.tag_at_head(found.root)
        except git.GitError:
            tag = None
        if ref is None:
            if tag is None:
                raise ConfigError("--pin tag needs the repository at a tag; pass --ref <tag>")
            return tag
        if tag != ref:
            raise ConfigError(f"{ref!r} is not a tag at {found.label}'s HEAD — check out the tag, or use --pin commit")
        return ref
    if pin != "commit":
        raise ConfigError(f"unknown pin {pin!r} — use commit, tag or none")
    return found.commit


def _target(found: Probe, to: Path | None) -> Path:
    """The file to write; ``--to`` counts as a directory unless it names a ``.toml`` file."""
    if to is None:
        return _default_target(found)
    if to.is_dir() or to.suffix != ".toml":
        return to / _file_name(found)
    return to


def _default_target(found: Probe) -> Path:
    return Path.home() / ".config" / "skillsets" / "conf.d" / _file_name(found)


def _file_name(found: Probe) -> str:
    return _UNSAFE.sub("-", found.label.replace("/", "-")) + ".toml"


def _prefix(found: Probe, namespace: str | None = None) -> str:
    if namespace:
        return namespace + "-"
    return _UNSAFE.sub("-", found.label.replace("/", "-")) + "-"


def _identity(url: str, root: Path) -> tuple[str | None, str]:
    parts = re.split(r"[/:]", url.rstrip("/"))
    name = parts[-1].removesuffix(".git") or root.name
    owner = parts[-2] if len(parts) >= 2 else None
    return owner, name


def _same_repo(left: str, right: str) -> bool:
    return left.rstrip("/").removesuffix(".git") == right.rstrip("/").removesuffix(".git")


def _discard(found: Probe) -> None:
    """Remove the temporary checkout behind ``found``, when it has one."""
    if found.temporary is not None:
        _remove(found.temporary)


def _clone(url: str, ref: str | None) -> Path:
    temporary = Path(tempfile.mkdtemp(prefix="skillsets-install-"))
    root = temporary / "repo"
    try:
        git.clone(url, root, ref=ref)
    except git.GitError as exc:
        _remove(temporary)
        raise ConfigError(f"cannot clone {url}: {exc}") from exc
    return root


def _remove(path: Path) -> None:
    """Delete a checkout, clearing the read-only bit git pack files carry on Windows."""

    def retry(function: Callable[..., object], target: str, _: object) -> None:
        os.chmod(target, stat.S_IWRITE)
        function(target)

    shutil.rmtree(path, onexc=retry, ignore_errors=True)
