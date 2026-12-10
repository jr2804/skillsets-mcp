"""Parse the skill sources named in the configuration.

A source is either a git locator in the style of `npx skills add` —

    owner/repo
    owner/repo@ref
    owner/repo/sub/dirs
    https://github.com/owner/repo
    https://github.com/owner/repo/tree/<branch>/<path>
    https://gitlab.example/group/sub/repo/-/tree/<branch>/<path>
    git@host:owner/repo.git
    ssh://git@host/owner/repo.git

— or a local directory (absolute, ``~/…`` or ``./…``). The string form can be
replaced by a table that adds `optional` and `ref`:

    { path = "owner/repo/sub/dirs", ref = "v1.2.0", optional = true }

A ref given that way becomes part of the source's name — ``owner/repo/sub/dirs@v1.2.0``,
the way the string form spells it — so that two refs of one repository stay two sources.
Only a git source takes a ref: a local directory has no history to pin, so a ``ref``
on one is refused rather than read and dropped.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from skillsets_mcp.errors import ConfigError

_URL = re.compile(r"^(?:https?|git|ssh|file)://", re.IGNORECASE)
_GIT_SSH = re.compile(r"^git@[^:]+:.+$")
_WINDOWS_ABS = re.compile(r"^[A-Za-z]:[\\/]")
_SHORTHAND = re.compile(r"^(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+)(?:/(?P<rest>.+))?$")
_REF = re.compile(r"^(?P<body>.+)@(?P<ref>[^/@]+)$")
_TREE = re.compile(r"^(?P<base>.+?)/(?:-/)?tree/(?P<ref>[^/]+)/(?P<subdir>.+)$")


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


@dataclass(frozen=True)
class LocalSource(Source):
    """A directory on this machine."""

    path: Path
    optional: bool = False


SkillSource = GitSource | LocalSource


def parse_source(spec: str | Mapping[str, Any], *, where: str) -> SkillSource:
    """Parse one ``sources`` entry, naming ``where`` in error messages."""
    if isinstance(spec, str):
        locator, ref, optional = spec, None, False
    elif isinstance(spec, Mapping):
        locator, ref, optional = _table(spec, where)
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
        return _named(_git(locator, body, ref, optional, where), key_ref)
    if _WINDOWS_ABS.match(body) or body.startswith(("/", "~", "./", "../", ".\\", "..\\")):
        return _local(locator, body, ref, optional, where)
    shorthand = _SHORTHAND.fullmatch(body)
    if shorthand is not None:
        return _named(_github(locator, shorthand, ref, optional, where), key_ref)
    return _local(locator, body, ref, optional, where)


def _local(locator: str, body: str, ref: str | None, optional: bool, where: str) -> LocalSource:
    """A directory on this machine.

    A ref on one is an error: nothing would honour it, so a configuration that
    asks for a pin would be served whatever the directory holds.
    """
    if ref is not None:
        raise ConfigError(f"{where}: source {locator!r} is a local path and cannot pin a ref")
    return LocalSource(locator=locator, path=Path(body).expanduser(), optional=optional)


def _named(source: GitSource, ref: str | None) -> GitSource:
    """Name a source after the ref its locator leaves out: ``owner/repo`` pinned to ``v1`` is ``owner/repo@v1``.

    The locator is the name a source is synced, locked and reported under. One repository
    pinned to two refs is two checkouts; while both answered to one name, the lock file
    kept a single entry and the later commit replaced the earlier.
    """
    if ref is None:
        return source
    return replace(source, locator=f"{source.locator}@{ref}")


def _table(spec: Mapping[str, Any], where: str) -> tuple[str, str | None, bool]:
    unknown = set(spec) - {"path", "ref", "optional"}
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
    return locator, ref, optional


def _split_ref(locator: str) -> tuple[str, str | None]:
    if locator.startswith("git@"):
        return locator, None
    match = _REF.fullmatch(locator)
    if match is not None:
        return match["body"], match["ref"]
    return locator, None


def _git(locator: str, body: str, ref: str | None, optional: bool, where: str) -> GitSource:
    tree = _TREE.fullmatch(body)
    subdir = None
    if tree is not None:
        if ref is not None:
            raise ConfigError(f"{where}: source {locator!r} names a ref twice")
        ref = tree["ref"]
        subdir = _subdir(tree["subdir"], locator, where)
        body = tree["base"]
    elif "/tree/" in body:
        raise ConfigError(f"{where}: source {locator!r} needs <branch>/<path> after /tree/")
    return GitSource(locator=locator, url=body, ref=ref, subdir=subdir, optional=optional)


def _github(locator: str, match: re.Match[str], ref: str | None, optional: bool, where: str) -> GitSource:
    rest = match["rest"]
    subdir = _subdir(rest, locator, where) if rest else None
    repo = match["repo"].removesuffix(".git")
    url = f"https://github.com/{match['owner']}/{repo}.git"
    return GitSource(locator=locator, url=url, ref=ref, subdir=subdir, optional=optional)


def _subdir(value: str, locator: str, where: str) -> str:
    parts = value.replace("\\", "/").split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ConfigError(f"{where}: source {locator!r} has an invalid subdirectory {value!r}")
    return "/".join(parts)
