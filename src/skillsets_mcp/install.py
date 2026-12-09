"""Install a skillset configuration from a repository.

A repository that wants to be installable keeps its configuration in the first
place `skillsets-mcp` looks:

- `[tool.skillsets] configs = [...]` in `pyproject.toml`
- `skillsets/*.toml`
- `skillsets.toml`
- `.config/skillsets.toml`
- `.config/skillsets/config.toml` (plus its `conf.d/*.toml` drop-ins)

`install` probes that order, renders the selected skillsets into one
self-contained file with every source pinned, and writes it to the discovery
directory — so a user never has to edit TOML by hand.

Machine-local variants are never probed: `name.local.toml`, `.name.toml` and
`.name.local.toml` are one machine's overrides, not part of what a repository publishes.
The three spellings are the hierarchy's own, so `_is_local` is the only place that knows
them.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import tempfile
import tomllib
from collections.abc import Callable
from contextlib import chdir
from dataclasses import dataclass
from pathlib import Path

from skillsets_mcp import git
from skillsets_mcp.catalog import expand_groups, resolve_skillset
from skillsets_mcp.config import Config, Group, Skillset, load_config
from skillsets_mcp.errors import CatalogError, ConfigError, SkillsetsError
from skillsets_mcp.sources import GitSource, LocalSource, SkillSource, parse_source

MARKER = "# Installed by skillsets-mcp"
#: The repository label in a marker line, e.g. `acme/lib` from "from acme/lib@abc123.".
_HEADER_OWNER = re.compile(r"^# Installed by skillsets-mcp from (.+?)(?:@| \(unpinned\))")
PIN_COMMENT = "# Pinned to commits on purpose: a tag can be re-pointed, a commit cannot."
CONFIG_FILES = (
    "pyproject.toml",
    "skillsets/*.toml",
    "skillsets.toml",
    ".config/skillsets.toml",
    ".config/skillsets/config.toml",
    ".config/skillsets/conf.d/*.toml",
)
_UNSAFE = re.compile(r"[^A-Za-z0-9_-]+")
_NAMESPACE = re.compile(r"^[A-Za-z0-9._-]+$")
_LOCAL_URL = re.compile(r"^file://", re.IGNORECASE)
#: A quoted string in a rendered file; source locators are the ones carrying `@` or `/`.
_QUOTED = re.compile(r'"([^"\n]*)"')
#: A rendered table: its ``(kind, name)`` identity plus the lines that declare it.
Block = tuple[tuple[str, str], list[str]]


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
) -> tuple[Path, tuple[str, ...], bool, bool]:
    """Install the configuration of ``repo``; return the target, names, change and re-pin.

    The target is the single file ``~/.config/skillsets/conf.d/<owner>-<repo>.toml``
    (or ``to``), and a marked file is APPEND-MERGED, never re-rendered wholesale: it
    keeps every ``[groups.*]`` and ``[skillsets.*]`` table it already declares, hand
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

    ``namespace`` renames what is written — ``<namespace>-<group>`` for groups and
    ``<namespace>-<name>`` for skillsets — while the pinned locators keep naming the
    repository they really come from. A namespaced install is therefore a distinct set
    of tables, so it is added next to an unprefixed one instead of replacing it.

    The fourth element says whether an existing same-repository file had its pins moved
    to the checkout just read, so a moved checkout is visible instead of "unchanged".
    """
    if _LOCAL_URL.match(repo):
        # A ``file://`` URL clones like any other repository, but its identity then reads as
        # owner ``file`` / ``tmp``/..., so every source inside it is rendered as an
        # ``owner/repo`` locator for a repository that does not exist and the written file
        # cannot be resolved. The directory form keeps those sources as local paths.
        raise ConfigError(
            f"install needs a repository, not the local path {repo!r} — pass the directory itself"
        )
    found = probe(repo, ref=ref)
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
    selected = (found.config.select(skillset),) if skillset is not None else found.config.skillsets
    names = tuple(_skillset_name(item.name, checked) for item in selected)
    target = _target(found, to)
    pinned = _pin(found, pin=pin, ref=ref)
    blocks = _blocks(found, selected, pinned=pinned, namespace=checked)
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


def probe(repo: str, *, ref: str | None = None) -> Probe:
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
        return _load(root, owner, name, url, commit)
    source = parse_source(repo, where="install")
    if not isinstance(source, GitSource):
        raise ConfigError(f"install needs a repository, not the local path {repo!r}")
    if ref is not None and source.ref is not None:
        raise ConfigError(f"{repo!r} names a ref twice")
    clone = _clone(source.url, ref if ref is not None else source.ref)
    try:
        owner, name = _identity(source.url, clone)
        return _load(clone, owner, name, source.url, git.head(clone), temporary=clone.parent)
    except Exception:
        _remove(clone.parent)
        raise


def installable(found: Probe) -> None:
    """Raise when ``install`` would refuse the repository, without writing anything.

    Listing a repository that ``install`` rejects — an escaping local source, a
    ``file://`` URL — would report it as usable, so both ``install --list`` forms
    render the tables first and fail here instead.
    """
    _blocks(found, found.config.skillsets, pinned=None)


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
            for item in found.config.skillsets:
                groups = expand_groups(found.config.groups, item.groups or tuple(found.config.groups))
                try:
                    count = f"{len(resolve_skillset(found.config, cache_root, item.name).skills)} skills"
                except SkillsetsError as exc:
                    lines.append(f"{item.name} — {item.title} ({len(groups)} group(s), {exc})")
                    continue
                lines.append(f"{item.name} — {item.title} ({count}, {len(groups)} group(s))")
    finally:
        _discard(found)
    return lines


def render(
    found: Probe,
    selected: tuple[Skillset, ...],
    *,
    pin: str,
    ref: str | None = None,
    namespace: str | None = None,
) -> str:
    """Render the selected skillsets as one self-contained TOML file.

    ``namespace`` prefixes the group names and the skillset names it writes; the
    pinned locators still name ``found``'s repository, so they stay truthful.
    """
    pinned = _pin(found, pin=pin, ref=ref)
    checked = _namespace(namespace)
    return _join(_header(found, pinned, mode=pin), _blocks(found, selected, pinned=pinned, namespace=checked))


def _namespace(namespace: str | None) -> str | None:
    """Validate ``namespace``: it becomes a TOML key and a group-name prefix."""
    if namespace is None:
        return None
    if not _NAMESPACE.match(namespace):
        raise CatalogError(f"invalid namespace {namespace!r} — use a non-empty name of letters, digits, '.', '_' or '-'")
    return namespace


def _skillset_name(name: str, namespace: str | None) -> str:
    """The skillset table name an install writes."""
    return f"{namespace}-{name}" if namespace else name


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
    """Every table the selection needs, groups first and each group exactly once."""
    prefix = _prefix(found, namespace)
    ordered: list[Group] = []
    seen: set[str] = set()
    for item in selected:
        for group in expand_groups(found.config.groups, item.groups or tuple(found.config.groups)):
            if group.name not in seen:
                seen.add(group.name)
                ordered.append(group)
    blocks: list[Block] = [
        (("group", prefix + group.name), _render_group(group, prefix=prefix, found=found, pin=pinned)) for group in ordered
    ]
    blocks.extend(
        (("skillset", _skillset_name(item.name, namespace)), _render_skillset(item, prefix=prefix, namespace=namespace))
        for item in selected
    )
    return blocks


def _join(header: list[str], blocks: list[Block]) -> str:
    lines = list(header)
    for _, body in blocks:
        lines.extend(body)
    return "\n".join(lines) + "\n"


def _merged(existing: str, blocks: list[Block], *, target: Path, found: Probe) -> str:
    """``existing`` plus only the tables it does not declare yet, everything else untouched.

    A key the file already carries is skipped, which is what makes appending a second
    skillset idempotent and what keeps hand edits — a retitled skillset stays retitled.
    That skip is only safe while the file still says what this repository says: a group
    whose sources were changed would be kept while the header claimed a pin those sources
    do not back, so such a table is refused instead (§4 of issue #1). A file written by
    another repository is refused too, whether or not it has anything to append.
    """
    declared = _declared(existing, target=target)
    reused = [key for key, body in blocks if key in declared and _diverged(existing, key, body, target=target)]
    if reused:
        kind, name = reused[0]
        raise ConfigError(
            f"{target} already declares {kind} {name!r} with different sources — "
            "install with --namespace <name> to keep both, or --force to replace the file",
        )
    owner = _owner(existing)
    kept = [key for key, _ in blocks if key in declared]
    if kept and owner != found.label:
        kind, name = kept[0]
        origin = f"was installed from {owner!r}, which" if owner else "does not name the repository it came from and"
        raise ConfigError(
            f"{target} {origin} already declares {kind} {name!r} — "
            "install with --namespace <name> to keep both, or --force to replace the file"
        )
    additions = [body for key, body in blocks if key not in declared]
    if not additions:
        return existing
    lines = existing.splitlines()
    for body in additions:
        lines.append("")
        lines.extend(body)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines) + "\n"


def _pins(text: str) -> tuple[tuple[str, str], ...]:
    """The ``(locator, pin)`` pairs a rendered or installed file names, in file order."""
    pairs = (quoted.rsplit("@", 1) for quoted in _QUOTED.findall(text) if "@" in quoted)
    return tuple((locator, pin) for locator, pin in pairs if not _is_group_reference(locator))


def _locators(text: str) -> tuple[str, ...]:
    """Every quote in ``text`` that names a source location rather than a group or a name."""
    return tuple(quoted for quoted in _QUOTED.findall(text) if not _is_group_reference(quoted))


def _is_group_reference(value: str) -> bool:
    """Whether a quoted value is a group, skillset or ref name rather than a source."""
    return "@" not in value and "/" not in value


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


def _owner(text: str) -> str | None:
    """The repository label an installed file names in its first line, if any."""
    first = text.splitlines()[0] if text else ""
    match = _HEADER_OWNER.match(first)
    return match.group(1) if match else None


def _diverged(existing: str, key: tuple[str, str], body: list[str], *, target: Path) -> bool:
    """Whether a group already in ``existing`` names different sources than the fresh render.

    Only groups are compared, and only by pin-stripped locator and child list: a pin that
    moved is what :func:`_repin` fixes, and a hand-retitled skillset is an edit to keep.
    A group whose sources point somewhere else is the silent override §4 of issue #1
    forbids — the file would keep a header pinning a commit those sources do not come from.
    """
    kind, name = key
    if kind != "group":
        return False
    current = _table(existing, "groups", name, target=target)
    rendered: dict[str, object] = _table("\n".join(body), "groups", name, target=target)
    return _locators_of(current) != _locators_of(rendered) or _children_of(current) != _children_of(rendered)


def _children_of(group: dict[str, object]) -> tuple[str, ...]:
    """A group's ``groups`` list as a tuple, empty when it names no children."""
    children = group.get("groups")
    return tuple(str(child) for child in children) if isinstance(children, list) else ()


def _table(text: str, section: str, name: str, *, target: Path) -> dict[str, object]:
    """The ``[<section>."<name>"]`` table of an installed file, or an empty one."""
    found = _parsed(text, target=target).get(section)
    table = found.get(name) if isinstance(found, dict) else None
    return table if isinstance(table, dict) else {}


def _parsed(text: str, *, target: Path) -> dict[str, object]:
    """An installed file parsed, with the one error a hand-broken file can raise."""
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{target} is not valid TOML — pass --force to replace it: {exc}") from exc


def _locators_of(group: dict[str, object]) -> set[str]:
    """A group's source locators, ignoring the pin each one was written at."""
    sources = group.get("sources")
    entries = sources if isinstance(sources, list) else []
    return {_without_pin(str(entry)) for entry in entries}


def _without_pin(entry: str) -> str:
    """``label/subdir@pin`` without the pin; a path containing ``@`` keeps it, no pin there."""
    head, _, tail = entry.rpartition("@")
    return head if tail and "/" not in tail else entry


def _declared(text: str, *, target: Path) -> set[tuple[str, str]]:
    """The ``(kind, name)`` identities an existing installed file already carries."""
    data = _parsed(text, target=target)
    groups = data.get("groups")
    skillsets = data.get("skillsets")
    declared: set[tuple[str, str]] = set()
    if isinstance(groups, dict):
        declared.update(("group", str(name)) for name in groups)
    if isinstance(skillsets, dict):
        declared.update(("skillset", str(name)) for name in skillsets)
    return declared


def _load(
    root: Path,
    owner: str | None,
    name: str,
    url: str | None,
    commit: str | None,
    *,
    temporary: Path | None = None,
) -> Probe:
    files = _probe_files(root)
    if not files:
        expected = ", ".join(CONFIG_FILES)
        raise ConfigError(f"{root} does not advertise a skillsets configuration — looked for {expected}")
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
    for pattern in CONFIG_FILES:
        if pattern == "pyproject.toml":
            found = _pyproject_configs(root)
        elif pattern == ".config/skillsets/config.toml":
            found = _config_and_dropins(root)
        else:
            found = _glob(root, pattern)
        if found:
            return found
    return ()


def _config_and_dropins(root: Path) -> tuple[Path, ...]:
    """`config.toml` and its `conf.d` drop-ins, in the order the hierarchy merges them."""
    main = root / ".config" / "skillsets" / "config.toml"
    present = (main,) if main.is_file() else ()
    return (*present, *_glob(root, ".config/skillsets/conf.d/*.toml"))


def _glob(root: Path, pattern: str) -> tuple[Path, ...]:
    """The pattern's matches, minus machine-local variants — those are never installed."""
    return tuple(path for path in sorted(root.glob(pattern)) if not _is_local(path))


def _is_local(path: Path) -> bool:
    """Whether a file is one of the hierarchy's machine-local variants.

    A shared `name.toml` is outranked by `name.local.toml`, `.name.toml` and
    `.name.local.toml`. Those are one machine's edits: installing them would publish
    somebody's overrides, and probing them next to the shared file would report the same
    group twice.
    """
    return path.name.startswith(".") or path.name.endswith(".local.toml")


def _contained(pyproject: Path, root: Path, files: tuple[Path, ...]) -> None:
    """Refuse a `configs` entry that leaves the repository.

    The probe reads what a repository advertises, so an entry like `../elsewhere.toml`
    would make the tool read a file the checkout does not own. Sources are checked the
    same way when they are rendered; this is the earlier, cheaper check.
    """
    base = root.resolve()
    for path in files:
        if not path.resolve().is_relative_to(base):
            raise ConfigError(
                f"{pyproject}: [tool.skillsets] names {path} outside the repository — "
                "an installable configuration may only use paths inside it",
            )


def _pyproject_configs(root: Path) -> tuple[Path, ...]:
    pyproject = root / "pyproject.toml"
    if not pyproject.is_file():
        return ()
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"{pyproject}: {exc}") from exc
    table = data.get("tool", {}).get("skillsets")
    if table is None:
        return ()
    configs = table.get("configs") if isinstance(table, dict) else None
    if configs is None:
        # No 'configs' means this project does not advertise its configuration here,
        # so probing continues instead of failing on metadata a host project carries.
        return ()
    if not isinstance(configs, list) or not all(isinstance(entry, str) for entry in configs):
        raise ConfigError(f"{pyproject}: [tool.skillsets] needs a list of paths in 'configs'")
    files = tuple(root / entry for entry in configs)
    _contained(pyproject, root, files)
    missing = [str(path) for path in files if not path.is_file()]
    if missing:
        raise ConfigError(f"{pyproject}: [tool.skillsets] names missing file(s): {', '.join(missing)}")
    local = [str(path) for path in files if _is_local(path)]
    if local:
        raise ConfigError(
            f"{pyproject}: [tool.skillsets] names machine-local file(s): {', '.join(local)}"
            " — a published configuration must not point at one machine's overrides",
        )
    return files


def _render_group(group: Group, *, prefix: str, found: Probe, pin: str | None) -> list[str]:
    name = prefix + group.name
    sources = ", ".join(_render_source(source, found=found, pin=pin, base=group.base) for source in group.sources)
    children = ", ".join(json.dumps(prefix + child) for child in group.groups)
    body = [f"[groups.{json.dumps(name)}]"]
    if sources:
        body.append(f"sources = [{sources}]")
    if children:
        body.append(f"groups = [{children}]")
    body.append("")
    return body


def _render_skillset(item: Skillset, *, prefix: str, namespace: str | None = None) -> list[str]:
    body = [f"[skillsets.{json.dumps(_skillset_name(item.name, namespace))}]"]
    body.append(f"title = {json.dumps(item.title)}")
    if item.description:
        body.append(f"description = {json.dumps(item.description)}")
    if item.groups is not None:
        # A skillset without a 'groups' key means "every group", which is what an
        # absent selection asks for. Writing `groups = []` would be an empty list and
        # the configuration rejects that, so absence is the only faithful spelling.
        body.append("groups = [" + ", ".join(json.dumps(prefix + child) for child in item.groups) + "]")
    body.append("")
    return body


def _render_source(source: SkillSource, *, found: Probe, pin: str | None, base: Path | None = None) -> str:
    if isinstance(source, GitSource):
        if _LOCAL_URL.match(source.url):
            raise ConfigError(
                f"source {source.locator!r} is a local path, not a repository — "
                "an installable configuration may only use paths inside it"
            )
        if found.url is not None and _same_repo(source.url, found.url):
            return json.dumps(_locator(found.label, source.subdir, pin))
    if isinstance(source, LocalSource):
        # A relative local path means what the file that declared it says it means, so
        # the containment check has to start from that file's directory too; resolving
        # from the repository root instead would reject a valid `skillsets/*.toml`.
        anchor = base if base is not None else found.root
        resolved = source.path if source.path.is_absolute() else (anchor / source.path)
        resolved = resolved.resolve()
        if not resolved.is_relative_to(found.root.resolve()):
            raise ConfigError(
                f"source {source.locator!r} is outside the repository — an installable configuration may only use paths inside it"
            )
        if found.url is None:
            # Without a remote there is no owner/repo locator to rewrite this into;
            # the checkout's own absolute path is the only honest pin.
            return json.dumps(resolved.as_posix())
        subdir = None if resolved == found.root.resolve() else resolved.relative_to(found.root.resolve()).as_posix()
        return json.dumps(_locator(found.label, subdir, pin))
    if source.optional or source.ref is not None:
        # A foreign repository: keep it a table only when it has something to say.
        # The ``path`` is rebuilt from the parsed URL, so the ref is named once —
        # in the ``ref`` key for a whole repository, in the ``/tree/`` segment for
        # a subdirectory (which is the only spelling the parser accepts for both).
        table: dict[str, str | bool] = {"path": _source_path(source)}
        if source.ref is not None and source.subdir is None:
            table["ref"] = source.ref
        if source.optional:
            table["optional"] = True
        return "{ " + ", ".join(f"{key} = {json.dumps(value)}" for key, value in table.items()) + " }"
    return json.dumps(source.locator)


def _source_path(source: GitSource) -> str:
    """The table ``path`` for a foreign git source, rebuilt so no ref is named twice."""
    if source.subdir is None:
        return source.url
    if source.ref is None:
        return source.locator
    return f"{source.url}/tree/{source.ref}/{source.subdir}"


def _locator(label: str, subdir: str | None, pin: str | None) -> str:
    """A same-repository locator: the bare repo at the root, else repo/subdir, then the pin."""
    body = f"{label}/{subdir}" if subdir else label
    return f"{body}@{pin}" if pin else body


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


def _remove(path: Path) -> None:
    """Delete a checkout, clearing the read-only bit git pack files carry on Windows."""

    def retry(function: Callable[..., object], target: str, _: object) -> None:
        os.chmod(target, stat.S_IWRITE)
        function(target)

    shutil.rmtree(path, onexc=retry, ignore_errors=True)


def _clone(url: str, ref: str | None) -> Path:
    temporary = Path(tempfile.mkdtemp(prefix="skillsets-install-"))
    root = temporary / "repo"
    try:
        git.clone(url, root, ref=ref)
    except git.GitError as exc:
        _remove(temporary)
        raise ConfigError(f"cannot clone {url}: {exc}") from exc
    return root
