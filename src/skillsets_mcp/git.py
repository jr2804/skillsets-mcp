"""Git access through dulwich, so no git executable is needed."""

from __future__ import annotations

import io
import os
import re
from pathlib import Path

from dulwich import porcelain
from dulwich.errors import NotGitRepository
from dulwich.repo import Repo

_SHA = re.compile(r"^[0-9a-f]{40}$")


class GitError(Exception):
    """A repository could not be cloned, updated or read."""


def clone(url: str, target: Path, *, ref: str | None = None) -> None:
    """Clone 'url' into 'target' and check out 'ref' when given."""
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        if ref is not None and is_sha(ref):
            _close(porcelain.clone(url, target, errstream=io.BytesIO()))
            porcelain.reset(target, "hard", ref)
        elif ref is None:
            _close(porcelain.clone(url, target, depth=1, errstream=io.BytesIO()))
        else:
            _close(porcelain.clone(url, target, depth=1, branch=ref, errstream=io.BytesIO()))
    except Exception as exc:
        raise GitError(_message(exc)) from exc


def _close(repo: Repo) -> None:
    """Close a clone's handle: Windows keeps every pack file locked until it is closed."""
    repo.close()


def update(target: Path, *, ref: str | None = None) -> str:
    """Fetch origin into 'target' and check out 'ref' (default: origin HEAD)."""
    try:
        with Repo(str(target)) as repo:
            depth = None if ref is not None and is_sha(ref) else 1
            porcelain.fetch(repo, "origin", depth=depth, quiet=True)
            porcelain.reset(repo, "hard", _treeish(repo, ref))
            return repo.head().decode()
    except Exception as exc:
        raise GitError(_message(exc)) from exc


def origin(target: Path) -> str | None:
    """The URL of the 'origin' remote, when there is one."""
    try:
        with Repo(str(target)) as repo:
            try:
                value = repo.get_config().get((b"remote", b"origin"), b"url")
            except KeyError:
                return None
    except Exception as exc:
        raise GitError(_message(exc)) from exc
    return value.decode() if value else None


def tag_at_head(target: Path) -> str | None:
    """The tag pointing exactly at HEAD, when there is one."""
    try:
        with Repo(str(target)) as repo:
            wanted = repo.head()
            for name in repo.refs:
                if name.startswith(b"refs/tags/") and repo.get_peeled(name) == wanted:
                    return name.removeprefix(b"refs/tags/").decode()
    except Exception as exc:
        raise GitError(_message(exc)) from exc
    return None


def head(target: Path) -> str:
    """The commit 'target' currently points at."""
    try:
        with Repo(str(target)) as repo:
            return repo.head().decode()
    except Exception as exc:
        raise GitError(_message(exc)) from exc


def _treeish(repo: Repo, ref: str | None) -> bytes:
    """The ref 'update' should reset to."""
    if ref is None:
        return b"refs/remotes/origin/HEAD"
    if is_sha(ref):
        return ref.encode()
    refs = repo.refs.keys()
    for candidate in (f"refs/remotes/origin/{ref}", f"refs/tags/{ref}"):
        if candidate.encode() in refs:
            return candidate.encode()
    return ref.encode()


def repo_root(path: Path) -> Path | None:
    """The working tree of the repository holding ``path``, or ``None`` when there is none.

    A declaration publishes paths, and those paths have to stay inside the
    repository that publishes them. Finding that repository needs the working
    tree, so it is looked up here — with dulwich, never with a git executable.
    """
    try:
        repo = Repo.discover(str(path))
    except NotGitRepository:
        return None
    try:
        if repo.bare:
            return None
        return Path(os.path.realpath(repo.path))
    finally:
        repo.close()


def is_sha(ref: str) -> bool:
    """Whether 'ref' is a full commit id."""
    return bool(_SHA.match(ref))


def _message(exc: Exception) -> str:
    return str(exc) or type(exc).__name__
