"""Tests for the dulwich git helper."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from dulwich import porcelain
from dulwich.refs import Ref
from dulwich.repo import Repo

from skillsets_mcp import git

AUTHOR = b"Test <test@example.com>"


def test_is_sha() -> None:
    assert git.is_sha("a" * 40)
    assert git.is_sha("0123456789abcdef0123456789abcdef01234567")
    assert not git.is_sha("main")
    assert not git.is_sha("v1")
    assert not git.is_sha("a" * 39)
    assert not git.is_sha("g" * 40)


def test_clone_checks_out_the_default_branch(tmp_path: Path) -> None:
    source = tmp_path / "source"
    commit = init_repo(source)
    target = tmp_path / "target"
    git.clone(str(source), target)
    assert (target / "a.txt").read_text(encoding="utf-8") == "one"
    assert git.head(target) == commit.decode()
    assert git.origin(target) == str(source)


def test_clone_checks_out_a_tag(tmp_path: Path) -> None:
    source = tmp_path / "source"
    commit = init_repo(source)
    porcelain.tag_create(str(source), "v1")
    target = tmp_path / "target"
    git.clone(str(source), target, ref="v1")
    assert git.head(target) == commit.decode()


def test_clone_checks_out_a_commit(tmp_path: Path) -> None:
    source = tmp_path / "source"
    first = init_repo(source)
    commit_change(source, "two")
    target = tmp_path / "target"
    git.clone(str(source), target, ref=first.decode())
    assert git.head(target) == first.decode()
    assert (target / "a.txt").read_text(encoding="utf-8") == "one"


def test_clone_reports_a_failure(tmp_path: Path) -> None:
    with pytest.raises(git.GitError):
        git.clone(str(tmp_path / "missing"), tmp_path / "target")


def test_clone_reports_a_bare_exception(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise ValueError("")

    monkeypatch.setattr(porcelain, "clone", fail)
    with pytest.raises(git.GitError, match="ValueError"):
        git.clone("https://example.invalid/x/y.git", tmp_path / "target")


def test_update_fetches_and_checks_out_the_new_tip(tmp_path: Path) -> None:
    source = tmp_path / "source"
    init_repo(source)
    target = tmp_path / "target"
    git.clone(str(source), target)
    second = commit_change(source, "two")
    assert git.update(target) == second.decode()
    assert (target / "a.txt").read_text(encoding="utf-8") == "two"


def test_update_asks_only_for_the_tracked_ref(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "source"
    init_repo(source)
    target = tmp_path / "target"
    git.clone(str(source), target)
    second = commit_change(source, "two")
    seen: list[list[bytes]] = []
    original = git.get_transport_and_path

    class SpyClient:
        def __init__(self, inner: Any) -> None:
            self.inner = inner

        def fetch(self, path: bytes, repo: Repo, *, determine_wants: Any, depth: int | None = None) -> Any:
            def spy(refs: dict[bytes, bytes], d: int | None = None) -> list[bytes]:
                seen.append(determine_wants({**refs, b"refs/heads/other": b"f" * 40}, d))
                return determine_wants(refs, d)

            return self.inner.fetch(path, repo, determine_wants=spy, depth=depth)

    def wrap(location: str, **kwargs: Any) -> tuple[SpyClient, str]:
        client, path = original(location, **kwargs)
        return SpyClient(client), path

    monkeypatch.setattr(git, "get_transport_and_path", wrap)
    assert git.update(target) == second.decode()
    assert seen == [[second]]


def test_update_checks_out_a_branch(tmp_path: Path) -> None:
    source = tmp_path / "source"
    init_repo(source)
    target = tmp_path / "target"
    git.clone(str(source), target)
    second = commit_change(source, "two")
    with Repo(str(source)) as repo:
        branch = repo.refs.follow(Ref(b"HEAD"))[0][-1].decode().removeprefix("refs/heads/")
    assert git.update(target, ref=branch) == second.decode()
    assert (target / "a.txt").read_text(encoding="utf-8") == "two"


def test_update_checks_out_a_tag(tmp_path: Path) -> None:
    source = tmp_path / "source"
    init_repo(source)
    target = tmp_path / "target"
    git.clone(str(source), target)
    second = commit_change(source, "two")
    porcelain.tag_create(str(source), "v2")
    assert git.update(target, ref="v2") == second.decode()
    assert (target / "a.txt").read_text(encoding="utf-8") == "two"


def test_update_checks_out_a_commit(tmp_path: Path) -> None:
    source = tmp_path / "source"
    first = init_repo(source)
    target = tmp_path / "target"
    git.clone(str(source), target)
    commit_change(source, "two")
    assert git.update(target, ref=first.decode()) == first.decode()
    assert (target / "a.txt").read_text(encoding="utf-8") == "one"


def commit_change(root: Path, text: str) -> bytes:
    repo = Repo(str(root))
    (root / "a.txt").write_text(text, encoding="utf-8", newline="\n")
    porcelain.add(repo, paths=["a.txt"])
    return porcelain.commit(repo, message=text.encode(), author=AUTHOR, committer=AUTHOR)


def test_update_rejects_an_unknown_ref(tmp_path: Path) -> None:
    source = tmp_path / "source"
    init_repo(source)
    target = tmp_path / "target"
    git.clone(str(source), target)
    with pytest.raises(git.GitError, match="ref 'nope' was not found on origin"):
        git.update(target, ref="nope")


def test_update_rejects_a_remote_without_head(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "source"
    init_repo(source)
    target = tmp_path / "target"
    git.clone(str(source), target)

    class NoHead:
        @staticmethod
        def fetch(path: bytes, repo: Repo, *, determine_wants: Any, depth: int | None = None) -> Any:
            return determine_wants({b"refs/heads/main": b"a" * 40}, depth)

    def wrap(_location: str, **kwargs: Any) -> tuple[NoHead, str]:
        return NoHead(), "origin"

    monkeypatch.setattr(git, "get_transport_and_path", wrap)
    with pytest.raises(git.GitError, match="origin does not advertise HEAD"):
        git.update(target)


def test_treeish_falls_back_to_an_unknown_ref(tmp_path: Path) -> None:
    source = tmp_path / "source"
    init_repo(source)
    with Repo(str(source)) as repo:
        assert git._treeish(repo, "nope") == b"nope"


def test_update_rejects_a_plain_directory(tmp_path: Path) -> None:
    directory = tmp_path / "plain"
    directory.mkdir()
    with pytest.raises(git.GitError):
        git.update(directory)


def test_head_rejects_a_plain_directory(tmp_path: Path) -> None:
    directory = tmp_path / "plain"
    directory.mkdir()
    with pytest.raises(git.GitError):
        git.head(directory)


def test_origin_without_a_remote(tmp_path: Path) -> None:
    source = tmp_path / "source"
    init_repo(source)
    assert git.origin(source) is None


def test_tag_at_head(tmp_path: Path) -> None:
    source = tmp_path / "source"
    init_repo(source)
    assert git.tag_at_head(source) is None
    porcelain.tag_create(str(source), "v1")
    assert git.tag_at_head(source) == "v1"


def init_repo(root: Path) -> bytes:
    """Create a repository with one commit and return the commit id."""
    root.mkdir(parents=True)
    repo = porcelain.init(str(root))
    (root / "a.txt").write_text("one", encoding="utf-8", newline="\n")
    porcelain.add(repo, paths=["a.txt"])
    return porcelain.commit(repo, message=b"one", author=AUTHOR, committer=AUTHOR)


def test_tag_at_head_rejects_a_plain_directory(tmp_path: Path) -> None:
    directory = tmp_path / "plain"
    directory.mkdir()
    with pytest.raises(git.GitError):
        git.tag_at_head(directory)
