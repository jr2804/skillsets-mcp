"""Parse the skill sources named in the configuration.

A source is one of:

- a backend-qualified repository source — ``gh:owner/repo``, ``cb:owner/repo``,
  ``gl:group/sub/repo`` or a custom backend from a ``[backends.<name>]`` table
- a full URL — ``https://…``, ``git@host:…``, ``file://…``, including repository
  ``/tree/<ref>/<path>`` URLs
- a local directory — absolute, ``~/…`` or ``./…`` (an unprefixed relative path is
  local too)

Repository sources have conventional roots: a path after the repository is relative
to ``skills/`` for skill sources and ``skillsets/`` for skillset declaration sources.
When the conventional directory does not exist the repository root is used instead;
``//`` forces a repository-root path.

The string form can be replaced by a table that adds ``optional``, ``ref``, ``kind``,
``select``, ``exclude``, ``omit``, ``frontmatter``, ``frontmatter_remove`` and
``patches``:

    { path = "gh:owner/repo", select = "sdo-*", exclude = "*-legacy" }
    { path = "gh:owner/repo/team", kind = "skillsets", select = "3gpp" }
    { path = "gh:owner/repo", omit = "assets/**", frontmatter = { license = "MIT" } }

``select`` and ``exclude`` are glob patterns; a pattern starting with ``re:`` is a
regular expression. ``omit`` globs are relative to each skill directory and cannot
match ``SKILL.md``. ``patches`` are unified-diff paths relative to the declaring
configuration file. Only a git source takes a ref: a local directory has no history
to pin, so a ``ref`` on one is refused rather than read and dropped.
"""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from skillsets_mcp.errors import ConfigError

_URL = re.compile(r"^(?:https?|git|ssh|file)://", re.IGNORECASE)
_GIT_SSH = re.compile(r"^git@[^:]+:.+$")
_WINDOWS_ABS = re.compile(r"^[A-Za-z]:[\\/]")
_BACKEND = re.compile(r"^(?P<name>[a-z][a-z0-9-]*):(?P<rest>.+)$")
_REF = re.compile(r"^(?P<body>.+)@(?P<ref>[^/@]+)$")
_TREE = re.compile(r"^(?P<base>.+?)/(?:-/)?tree/(?P<ref>[^/]+)/(?P<subdir>.+)$")

KINDS = ("skills", "skillsets")
_CONVENTIONAL = {"skills": "skills", "skillsets": "skillsets"}


@dataclass(frozen=True)
class Backend:
    """A repository host: the URL template and how many path segments name a repository."""

    name: str
    url: str
    repo_segments: int | None = None


#: Built-in backends. ``gh`` and ``cb`` know a repository is two segments; ``gl``
#: namespaces can nest, so it uses ``//`` to separate repository from subdirectory.
BUILTIN_BACKENDS: Mapping[str, Backend] = {
    "gh": Backend("gh", "https://github.com/{repo}.git", 2),
    "cb": Backend("cb", "https://codeberg.org/{repo}.git", 2),
    "gl": Backend("gl", "https://gitlab.com/{repo}.git", None),
}


@dataclass(frozen=True)
class Source:
    """A source as the configuration names it.

    ``locator`` is the name a source is synced, locked and reported under: the string it
    was written as, or ``path@ref`` when the ref came from the table's ``ref`` key.
    """

    locator: str


@dataclass(frozen=True)
class GitSource(Source):
    """A git repository, optionally pinned to a ref and narrowed to a subdirectory."""

    url: str
    ref: str | None = None
    subdir: str | None = None
    optional: bool = False
    kind: str = "skills"
    select: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    omit: tuple[str, ...] = ()
    frontmatter: Mapping[str, Any] = field(default_factory=dict)
    frontmatter_remove: tuple[str, ...] = ()
    patches: tuple[str, ...] = ()
    #: Whether ``subdir`` is relative to the repository root instead of the conventional root.
    from_root: bool = False
    #: The backend name and repository path when this source was written with a backend prefix.
    backend: str | None = None
    repo_path: str | None = None


@dataclass(frozen=True)
class LocalSource(Source):
    """A directory on this machine."""

    path: Path
    optional: bool = False
    kind: str = "skills"
    select: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    omit: tuple[str, ...] = ()
    frontmatter: Mapping[str, Any] = field(default_factory=dict)
    frontmatter_remove: tuple[str, ...] = ()
    patches: tuple[str, ...] = ()


SkillSource = GitSource | LocalSource


@dataclass(frozen=True)
class _Options:
    """The optional source-table keys shared by every source shape."""

    optional: bool = False
    kind: str = "skills"
    select: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    omit: tuple[str, ...] = ()
    frontmatter: Mapping[str, Any] = field(default_factory=dict)
    frontmatter_remove: tuple[str, ...] = ()
    patches: tuple[str, ...] = ()


def has_shaping(source: SkillSource) -> bool:
    """Whether ``source`` changes its skills before serving them."""
    return bool(source.omit or source.frontmatter or source.frontmatter_remove or source.patches)


def validate_backend(name: str, body: Mapping[str, Any], where: str) -> Backend:
    """Read one ``[backends.<name>]`` table."""
    if not re.fullmatch(r"[a-z][a-z0-9-]*", name):
        raise ConfigError(f"{where}: a backend name must be lowercase letters, digits and '-'")
    unknown = set(body) - {"url", "repo_segments"}
    if unknown:
        raise ConfigError(f"{where}: unknown key(s): {', '.join(sorted(unknown))} — expected: repo_segments, url")
    url = body.get("url")
    if not isinstance(url, str) or not url.strip():
        raise ConfigError(f"{where}: 'url' must be a non-empty string")
    if "{repo}" not in url:
        raise ConfigError(f"{where}: 'url' must contain {{repo}}")
    segments = body.get("repo_segments")
    if segments is not None and (isinstance(segments, bool) or not isinstance(segments, int) or segments < 1):
        raise ConfigError(f"{where}: 'repo_segments' must be a positive integer")
    return Backend(name=name, url=url, repo_segments=segments)


def is_selected(name: str, select: Sequence[str], exclude: Sequence[str]) -> bool:
    """Whether ``name`` passes a source's select/exclude patterns."""
    if select and not matches(name, select):
        return False
    return not (exclude and matches(name, exclude))


def matches(name: str, patterns: Sequence[str]) -> bool:
    """Whether ``name`` matches any glob or ``re:`` pattern."""
    for pattern in patterns:
        if pattern.startswith("re:"):
            if re.search(pattern[3:], name):
                return True
        elif fnmatch.fnmatchcase(name, pattern):
            return True
    return False


def parse_source(
    spec: str | Mapping[str, Any],
    *,
    where: str,
    backends: Mapping[str, Backend] | None = None,
    default_kind: str = "skills",
) -> SkillSource:
    """Parse one ``sources`` entry, naming ``where`` in error messages."""
    if isinstance(spec, str):
        locator, ref, options = spec, None, _Options(kind=default_kind)
    elif isinstance(spec, Mapping):
        locator, ref, options = _table(spec, where, default_kind)
    else:
        raise ConfigError(f"{where}: a source must be a string or a table, not {type(spec).__name__}")
    locator = locator.strip()
    if not locator:
        raise ConfigError(f"{where}: empty source")
    body, inline_ref = _split_ref(locator)
    if ref is not None and inline_ref is not None:
        raise ConfigError(f"{where}: source {locator!r} names a ref twice")
    # Only the table's ``ref`` key states a ref the locator leaves out; read it before a
    # ``/tree/<ref>/`` URL hands its own ref back as if it were this one.
    key_ref = ref if ref is not None and inline_ref is None else None
    ref = ref if ref is not None else inline_ref
    if _URL.match(body) or _GIT_SSH.match(body):
        return _named(_git(locator, body, ref, options, where=where), key_ref)
    if _WINDOWS_ABS.match(body) or body.startswith(("/", "~", "./", "../", ".\\", "..\\")):
        return _local(locator, body, ref, options, where=where)
    prefix = _BACKEND.match(body)
    if prefix is not None:
        available = {**BUILTIN_BACKENDS, **(backends or {})}
        name = prefix["name"]
        backend = available.get(name)
        if backend is None:
            known = ", ".join(sorted(available))
            raise ConfigError(f"{where}: source {locator!r} names unknown backend {name!r} — known: {known}")
        return _named(_backend_source(locator, backend, prefix["rest"], ref, options, where=where), key_ref)
    return _local(locator, body, ref, options, where=where)


def _local(
    locator: str,
    body: str,
    ref: str | None,
    options: _Options,
    *,
    where: str,
) -> LocalSource:
    """A directory on this machine.

    A ref on one is an error: nothing would honour it, so a configuration that
    asks for a pin would be served whatever the directory holds.
    """
    if ref is not None:
        raise ConfigError(f"{where}: source {locator!r} is a local path and cannot pin a ref")
    return LocalSource(
        locator=locator,
        path=Path(body).expanduser(),
        optional=options.optional,
        kind=options.kind,
        select=options.select,
        exclude=options.exclude,
        omit=options.omit,
        frontmatter=options.frontmatter,
        frontmatter_remove=options.frontmatter_remove,
        patches=options.patches,
    )


def _named(source: GitSource, ref: str | None) -> GitSource:
    """Name a source after the ref its locator leaves out: ``owner/repo`` pinned to ``v1`` is ``owner/repo@v1``.

    The locator is the name a source is synced, locked and reported under. One repository
    pinned to two refs is two checkouts; while both answered to one name, the lock file
    kept a single entry and the later commit replaced the earlier.
    """
    if ref is None:
        return source
    return replace(source, locator=f"{source.locator}@{ref}")


def _table(
    spec: Mapping[str, Any],
    where: str,
    default_kind: str,
) -> tuple[str, str | None, _Options]:
    keys = {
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
    }
    unknown = set(spec) - keys
    if unknown:
        raise ConfigError(f"{where}: unknown source key(s): {', '.join(sorted(unknown))}")
    locator = spec.get("path")
    if not isinstance(locator, str):
        raise ConfigError(f"{where}: a source table needs a string 'path'")
    ref = spec.get("ref")
    if ref is not None and not isinstance(ref, str):
        raise ConfigError(f"{where}: source {locator!r} has a non-string 'ref'")
    optional = spec.get("optional", False)
    if not isinstance(optional, bool):
        raise ConfigError(f"{where}: source {locator!r} has a non-boolean 'optional'")
    kind = spec.get("kind", default_kind)
    if kind not in KINDS:
        raise ConfigError(f"{where}: source {locator!r} has an invalid 'kind' {kind!r} — use skills or skillsets")
    return (
        locator,
        ref,
        _Options(
            optional=optional,
            kind=kind,
            select=_patterns(spec, "select", locator, where),
            exclude=_patterns(spec, "exclude", locator, where),
            omit=_omit_patterns(spec, locator, where),
            frontmatter=_frontmatter(spec, locator, where),
            frontmatter_remove=_patterns(spec, "frontmatter_remove", locator, where),
            patches=_patterns(spec, "patches", locator, where),
        ),
    )


def _omit_patterns(spec: Mapping[str, Any], locator: str, where: str) -> tuple[str, ...]:
    patterns = _patterns(spec, "omit", locator, where)
    for pattern in patterns:
        parts = pattern.split("/")
        if pattern.startswith("/") or "\\" in pattern or _WINDOWS_ABS.match(pattern) or any(part in {"", ".", ".."} for part in parts):
            raise ConfigError(f"{where}: source {locator!r} has an invalid omit pattern {pattern!r} — use a relative path")
        if omit_matches("SKILL.md", pattern):
            raise ConfigError(f"{where}: source {locator!r} omit pattern {pattern!r} would match SKILL.md")
    return patterns


def _frontmatter(spec: Mapping[str, Any], locator: str, where: str) -> Mapping[str, Any]:
    value = spec.get("frontmatter")
    if value is None:
        return {}
    if not isinstance(value, Mapping) or not all(isinstance(key, str) and key.strip() for key in value):
        raise ConfigError(f"{where}: source {locator!r}: 'frontmatter' must be a table with non-empty keys")
    return dict(value)


def omit_matches(relative: str, pattern: str) -> bool:
    """Whether a file path relative to a skill directory matches an omit pattern."""
    return re.fullmatch(_glob_regex(pattern), relative) is not None


def _glob_regex(pattern: str) -> str:
    """Translate an omit glob into a regex: ``*`` stays in one segment, ``**`` crosses them."""
    parts: list[str] = []
    index = 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            parts.append("(?:.*/)?")
            index += 3
        elif pattern.startswith("**", index):
            parts.append(".*")
            index += 2
        elif pattern[index] == "*":
            parts.append("[^/]*")
            index += 1
        else:
            parts.append(re.escape(pattern[index]))
            index += 1
    return "^" + "".join(parts) + "$"


def _patterns(spec: Mapping[str, Any], key: str, locator: str, where: str) -> tuple[str, ...]:
    value = spec.get(key)
    if value is None:
        return ()
    if isinstance(value, str):
        values = (value,)
    elif isinstance(value, list) and value and all(isinstance(item, str) and item.strip() for item in value):
        values = tuple(value)
    else:
        raise ConfigError(f"{where}: source {locator!r} has an invalid '{key}' — use a pattern or a non-empty list of patterns")
    for pattern in values:
        if pattern.startswith("re:"):
            try:
                re.compile(pattern[3:])
            except re.error as exc:
                raise ConfigError(f"{where}: source {locator!r} has an invalid regex {pattern!r}: {exc}") from exc
    return values


def _split_ref(locator: str) -> tuple[str, str | None]:
    if locator.startswith("git@"):
        return locator, None
    match = _REF.fullmatch(locator)
    if match is not None:
        return match["body"], match["ref"]
    return locator, None


def _git(
    locator: str,
    body: str,
    ref: str | None,
    options: _Options,
    *,
    where: str,
) -> GitSource:
    tree = _TREE.fullmatch(body)
    subdir = None
    from_root = False
    if tree is not None:
        if ref is not None:
            raise ConfigError(f"{where}: source {locator!r} names a ref twice")
        ref = tree["ref"]
        root_tree = tree["subdir"] == "."
        subdir = None if root_tree else _subdir(tree["subdir"], locator, where, conventional=None)
        from_root = True
        body = tree["base"]
    elif "/tree/" in body:
        raise ConfigError(f"{where}: source {locator!r} needs <branch>/<path> after /tree/")
    return GitSource(
        locator=locator,
        url=body,
        ref=ref,
        subdir=subdir,
        optional=options.optional,
        kind=options.kind,
        select=options.select,
        exclude=options.exclude,
        omit=options.omit,
        frontmatter=options.frontmatter,
        frontmatter_remove=options.frontmatter_remove,
        patches=options.patches,
        from_root=from_root,
    )


def _backend_source(
    locator: str,
    backend: Backend,
    rest: str,
    ref: str | None,
    options: _Options,
    *,
    where: str,
) -> GitSource:
    if backend.repo_segments is not None:
        parts = rest.replace("\\", "/").split("/")
        if len(parts) < backend.repo_segments:
            raise ConfigError(f"{where}: source {locator!r} needs a repository path after {backend.name}:")
        repo_parts = parts[: backend.repo_segments]
        remaining = parts[backend.repo_segments :]
        from_root = False
        if remaining and remaining[0] == "":
            from_root = True
            remaining = remaining[1:]
        repo_path = "/".join(repo_parts)
        subdir_raw = "/".join(remaining) if remaining else None
    elif "//" in rest:
        repo_path, _, subdir_raw = rest.partition("//")
        from_root = True
    else:
        repo_path, subdir_raw, from_root = rest, None, False
    repo_path = repo_path.removesuffix(".git")
    _repository_path(repo_path, locator, where)
    if subdir_raw == "":
        subdir_raw = None
    subdir = None if subdir_raw is None else _subdir(subdir_raw, locator, where, conventional=None if from_root else options.kind)
    url = backend.url.replace("{repo}", repo_path)
    return GitSource(
        locator=locator,
        url=url,
        ref=ref,
        subdir=subdir,
        optional=options.optional,
        kind=options.kind,
        select=options.select,
        exclude=options.exclude,
        omit=options.omit,
        frontmatter=options.frontmatter,
        frontmatter_remove=options.frontmatter_remove,
        patches=options.patches,
        from_root=from_root,
        backend=backend.name,
        repo_path=repo_path,
    )


def _repository_path(value: str, locator: str, where: str) -> None:
    parts = value.split("/")
    if not value or any(part in {"", ".", ".."} for part in parts):
        raise ConfigError(f"{where}: source {locator!r} has an invalid repository path {value!r}")


def _subdir(value: str, locator: str, where: str, *, conventional: str | None) -> str | None:
    parts = value.replace("\\", "/").split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ConfigError(f"{where}: source {locator!r} has an invalid subdirectory {value!r}")
    if conventional is not None and parts and parts[0] == conventional_root(conventional):
        parts = parts[1:]
    return "/".join(parts) if parts else None


def conventional_root(kind: str) -> str:
    """The conventional directory for a source kind."""
    return _CONVENTIONAL[kind]
