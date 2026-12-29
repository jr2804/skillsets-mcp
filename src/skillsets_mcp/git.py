"""Git access through dulwich, so no git executable is needed."""

from __future__ import annotations

import io
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol

from dulwich import porcelain
from dulwich.client import get_transport_and_path
from dulwich.errors import NotGitRepository
from dulwich.objects import ObjectID
from dulwich.refs import Ref
from dulwich.repo import Repo

_SHA = re.compile(r"^[0-9a-f]{40}$")


class GitError(Exception):
    """A repository could not be cloned, updated or read."""


class _Wants(Protocol):
    """A determine_wants callback accepted by dulwich's fetch."""

    def __call__(self, refs: Mapping[Ref, ObjectID], depth: int | None = None) -> list[ObjectID]:
        """Select the object IDs to fetch from the advertised refs."""
        ...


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
            _fetch(repo, ref, depth=depth)
            porcelain.reset(repo, "hard", _treeish(repo, ref))
            return repo.head().decode()
    except Exception as exc:
        raise GitError(_message(exc)) from exc


def _fetch(repo: Repo, ref: str | None, *, depth: int | None) -> None:
    """Fetch the one ref 'update' will check out.

    A shallow fetch has to name an advertised tip. Asking for every remote ref
    — dulwich's default — mixes shallow boundary commits and unrelated remote
    refs into the wants, which a server may refuse on a warm cache.
    """
    remote_name, remote_location = porcelain.get_remote_repo(repo, "origin")
    client, path = get_transport_and_path(
        remote_location,
        config=repo.get_config_stack(),
        operation="fetch",
        quiet=True,
    )
    wants = None if depth is None else _wants(ref)
    result = client.fetch(path.encode(), repo, determine_wants=wants, depth=depth)
    if remote_name is not None:
        porcelain._import_remote_refs(repo.refs, remote_name, result.refs)


def _wants(ref: str | None) -> _Wants:
    """A wants callback that selects only 'ref' among the advertised refs."""

    def choose(refs: Mapping[Ref, ObjectID], depth: int | None = None) -> list[ObjectID]:
        del depth
        if ref is None:
            head = refs.get(Ref(b"HEAD"))
            if head is not None:
                return [head]
            raise GitError("origin does not advertise HEAD")
        encoded = ref.encode()
        for name in (Ref(b"refs/heads/" + encoded), Ref(b"refs/tags/" + encoded)):
            if name in refs:
                return [refs[name]]
        raise GitError(f"ref {ref!r} was not found on origin")

    return choose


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


def submodule_paths(root: Path) -> tuple[str, ...]:
    """Gitlink (submodule) paths recorded in the index of the repository at ``root``."""
    try:
        with Repo(str(root)) as repo:
            index = repo.open_index()
            return tuple(sorted(path.decode("utf-8", "replace") for path, entry in index.items() if getattr(entry, "mode", 0) == 0o160000))
    except Exception as exc:
        raise GitError(_message(exc)) from exc


def is_sha(ref: str) -> bool:
    """Whether 'ref' is a full commit id."""
    return bool(_SHA.match(ref))


def _message(exc: Exception) -> str:
    return str(exc) or type(exc).__name__
