"""Tests for fetching git sources."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from skillsets_mcp import sync as sync_module
from skillsets_mcp.cache import source_dir
from skillsets_mcp.errors import SyncError
from skillsets_mcp.sources import GitSource, LocalSource
from skillsets_mcp.sync import materialise, sync_sources

SOURCE = GitSource(locator="owner/repo/skills/x", url="https://github.com/owner/repo.git", subdir="skills/x")


def test_materialise_clones_and_updates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(sync_module, "_git", recorder(calls))
    target = tmp_path / "cache" / "repo"
    assert materialise(SOURCE, target, subdirs=("skills/x",)) == "abc123"
    assert calls[0][:2] == ("clone", "--filter=blob:none")
    assert ("-C", str(target), "sparse-checkout", "set", "--cone", "skills/x") in calls
    assert calls[-1] == ("-C", str(target), "rev-parse", "HEAD")


def test_materialise_grows_the_sparse_set(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, ...]] = []

    def fake_git(*args: str) -> str:
        calls.append(args)
        if args[-2:] == ("rev-parse", "HEAD"):
            return "abc123\n"
        if args[-1:] == ("list",):
            return "a\nb\n"
        return ""

    monkeypatch.setattr(sync_module, "_git", fake_git)
    target = tmp_path / "repo"
    (target / ".git" / "info").mkdir(parents=True)
    (target / ".git" / "info" / "sparse-checkout").write_text("x", encoding="utf-8")
    materialise(SOURCE, target, subdirs=("c",))
    assert ("-C", str(target), "sparse-checkout", "set", "--cone", "a", "b", "c") in calls


def test_materialise_reuses_an_existing_checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(sync_module, "_git", recorder(calls))
    target = tmp_path / "repo"
    (target / ".git").mkdir(parents=True)
    materialise(SOURCE, target)
    assert all(call[0] != "clone" for call in calls)


def test_materialise_rejects_a_foreign_directory(tmp_path: Path) -> None:
    target = tmp_path / "repo"
    target.mkdir()
    with pytest.raises(SyncError, match="not a git checkout"):
        materialise(SOURCE, target)


def test_materialise_without_subdir_disables_sparse(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(sync_module, "_git", recorder(calls))
    target = tmp_path / "repo"
    (target / ".git" / "info").mkdir(parents=True)
    (target / ".git" / "info" / "sparse-checkout").write_text("x", encoding="utf-8")
    materialise(SOURCE, target)
    assert ("-C", str(target), "sparse-checkout", "disable") in calls


def test_materialise_without_subdir_and_without_sparse(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(sync_module, "_git", recorder(calls))
    target = tmp_path / "repo"
    (target / ".git").mkdir(parents=True)
    materialise(SOURCE, target)
    assert not any("sparse-checkout" in call for call in calls)


def test_git_failure_reports_the_last_line(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        sync_module.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(returncode=128, stdout="", stderr="fatal: nope\nmore detail\n"),
    )
    with pytest.raises(SyncError, match="failed: more detail"):
        sync_module._git("fetch")


def test_git_failure_without_output(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sync_module.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=3, stdout="", stderr=""))
    with pytest.raises(SyncError, match="exit code 3"):
        sync_module._git("fetch")


def test_git_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    def explode(*args: object, **kwargs: object) -> None:
        raise FileNotFoundError

    monkeypatch.setattr(sync_module.subprocess, "run", explode)
    with pytest.raises(SyncError, match="not installed"):
        sync_module._git("fetch")


def test_sync_sources_local_only(tmp_path: Path) -> None:
    result = sync_sources([LocalSource(locator="/x", path=tmp_path)], tmp_path / "cache")
    assert result.commits == {}
    assert result.skipped == ()
    assert result.lock is None


def test_sync_sources_groups_one_checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(sync_module, "_git", recorder(calls))
    first = GitSource(locator="owner/repo/a", url="https://github.com/owner/repo.git", subdir="a")
    second = GitSource(locator="owner/repo/b", url="https://github.com/owner/repo.git", subdir="b")
    result = sync_sources([first, second], tmp_path)
    assert result.commits == {"owner/repo/a": "abc123", "owner/repo/b": "abc123"}
    assert len([call for call in calls if call[0] == "clone"]) == 1
    assert ("-C", str(source_dir(tmp_path, first)), "sparse-checkout", "set", "--cone", "a", "b") in calls
    assert result.lock is not None


def test_sync_sources_whole_repo_wins_over_subdirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(sync_module, "_git", recorder(calls))
    whole = GitSource(locator="owner/repo", url="https://github.com/owner/repo.git")
    narrow = GitSource(locator="owner/repo/a", url="https://github.com/owner/repo.git", subdir="a")
    sync_sources([whole, narrow], tmp_path)
    assert not any("sparse-checkout" in call for call in calls)


def recorder(calls: list[tuple[str, ...]], *, rev: str = "abc123\n") -> Callable[..., str]:
    def fake_git(*args: str) -> str:
        calls.append(args)
        return rev if args[-2:] == ("rev-parse", "HEAD") else ""

    return fake_git


def test_sync_sources_optional_failure_is_skipped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: str) -> str:
        raise SyncError("git fetch failed: nope")

    monkeypatch.setattr(sync_module, "_git", fail)
    optional = GitSource(locator="owner/repo", url="https://github.com/owner/repo.git", optional=True)
    result = sync_sources([optional], tmp_path)
    assert result.commits == {}
    assert result.skipped == (("owner/repo", "git fetch failed: nope"),)
    assert result.lock is None


def test_sync_sources_strict_failure_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: str) -> str:
        raise SyncError("nope")

    monkeypatch.setattr(sync_module, "_git", fail)
    strict = GitSource(locator="owner/repo", url="https://github.com/owner/repo.git")
    optional = GitSource(locator="owner/repo", url="https://github.com/owner/repo.git", optional=True)
    with pytest.raises(SyncError, match="nope"):
        sync_sources([strict, optional], tmp_path)


def test_git_returns_stdout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sync_module.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout="abc\n", stderr=""))

    assert sync_module._git("--version") == "abc\n"
