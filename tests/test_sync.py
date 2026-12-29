"""Tests for fetching git sources."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from skillsets_mcp import git
from skillsets_mcp import sync as sync_module
from skillsets_mcp.cache import LockEntry, LockState, source_dir, write_lock
from skillsets_mcp.errors import SyncError
from skillsets_mcp.sources import GitSource, LocalSource, parse_source
from skillsets_mcp.sync import ensure_cached, materialise, sync_sources

SOURCE = GitSource(locator="owner/repo/skills/x", url="https://github.com/owner/repo.git", subdir="skills/x")


def test_materialise_clones_a_new_checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str, str | None]] = []
    monkeypatch.setattr(sync_module.git, "clone", lambda url, target, *, ref=None: calls.append((url, str(target), ref)))
    monkeypatch.setattr(sync_module.git, "head", lambda target: "abc123")
    target = tmp_path / "cache" / "repo"
    assert materialise(SOURCE, target) == "abc123"
    assert calls == [("https://github.com/owner/repo.git", str(target), None)]


def test_ensure_cached_clones_a_missing_checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(sync_module.git, "clone", lambda url, target, *, ref=None: calls.append((url, str(target))))
    monkeypatch.setattr(sync_module.git, "head", lambda target: "abc123")
    target = tmp_path / "cache" / "repo"
    ensure_cached(SOURCE, target)
    assert calls == [("https://github.com/owner/repo.git", str(target))]


def test_ensure_cached_leaves_an_existing_checkout_untouched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: object, **kwargs: object) -> str:
        raise AssertionError("an existing checkout must not be fetched")

    monkeypatch.setattr(sync_module.git, "update", fail)
    monkeypatch.setattr(sync_module.git, "clone", fail)
    target = tmp_path / "repo"
    (target / ".git").mkdir(parents=True)
    ensure_cached(SOURCE, target)
    assert target.exists()


def test_materialise_updates_an_existing_checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str | None]] = []

    def update(target: Path, *, ref: str | None = None) -> str:
        calls.append((str(target), ref))
        return "def456"

    monkeypatch.setattr(sync_module.git, "update", update)
    target = tmp_path / "repo"
    (target / ".git").mkdir(parents=True)
    assert materialise(SOURCE, target) == "def456"
    assert calls == [(str(target), None)]


def test_materialise_rejects_a_foreign_directory(tmp_path: Path) -> None:
    target = tmp_path / "repo"
    target.mkdir()
    with pytest.raises(SyncError, match="not a git checkout"):
        materialise(SOURCE, target)


def test_materialise_removes_a_failed_clone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(url: str, target: Path, *, ref: str | None = None) -> None:
        (target / ".git").mkdir(parents=True)
        raise git.GitError("boom")

    monkeypatch.setattr(sync_module.git, "clone", fail)
    target = tmp_path / "repo"
    with pytest.raises(SyncError, match="cannot clone https://github.com/owner/repo.git: boom"):
        materialise(SOURCE, target)
    assert not target.exists()


def test_materialise_keeps_a_checkout_when_the_fetch_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(target: Path, *, ref: str | None = None) -> str:
        raise git.GitError("offline")

    monkeypatch.setattr(sync_module.git, "update", fail)
    target = tmp_path / "repo"
    (target / ".git").mkdir(parents=True)
    with pytest.raises(SyncError) as caught:
        materialise(SOURCE, target)
    message = str(caught.value)
    assert message.startswith("cannot fetch https://github.com/owner/repo.git: offline")
    assert f"(cache entry {target}; remove it and run sync again)" in message
    assert target.exists()


def test_sync_sources_local_only(tmp_path: Path) -> None:
    result = sync_sources([LocalSource(locator="/x", path=tmp_path)], tmp_path / "cache")
    assert result.commits == {}
    assert result.skipped == ()
    assert result.lock is None


def test_sync_sources_groups_one_checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Path] = []

    def fake(source: GitSource, target: Path) -> str:
        calls.append(target)
        return "abc123"

    monkeypatch.setattr(sync_module, "materialise", fake)
    first = GitSource(locator="owner/repo/a", url="https://github.com/owner/repo.git", subdir="a")
    second = GitSource(locator="owner/repo/b", url="https://github.com/owner/repo.git", subdir="b")
    result = sync_sources([first, second], tmp_path)
    assert result.commits == {"owner/repo/a": "abc123", "owner/repo/b": "abc123"}
    assert calls == [source_dir(tmp_path, first)]
    assert result.lock is not None
    assert 'commit = "abc123"' in result.lock.read_text(encoding="utf-8")


def test_sync_sources_separates_refs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def fake(source: GitSource, target: Path) -> str:
        calls.append(source.locator)
        return source.locator

    monkeypatch.setattr(sync_module, "materialise", fake)
    first = GitSource(locator="owner/repo/a", url="https://github.com/owner/repo.git", ref="v1")
    second = GitSource(locator="owner/repo/b", url="https://github.com/owner/repo.git", ref="v2")
    result = sync_sources([first, second], tmp_path)
    assert calls == ["owner/repo/a", "owner/repo/b"]
    assert len(result.commits) == 2


def test_sync_sources_locks_each_ref_of_one_repository_under_its_own_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The tip and a pinned ref of one repository are two checkouts, so they cannot share a lock entry."""

    def fake(source: GitSource, target: Path) -> str:
        return f"commit-{source.ref or 'tip'}"

    monkeypatch.setattr(sync_module, "materialise", fake)
    tip = parse_source("gh:owner/repo", where="conf")
    pinned = [parse_source({"path": "gh:owner/repo", "ref": ref}, where="conf") for ref in ("v1", "v2")]
    result = sync_sources([tip, *pinned], tmp_path)
    assert result.commits == {"gh:owner/repo": "commit-tip", "gh:owner/repo@v1": "commit-v1", "gh:owner/repo@v2": "commit-v2"}
    assert result.lock is not None
    locked = tomllib.loads(result.lock.read_text(encoding="utf-8"))["sources"]
    assert {name: entry["ref"] for name, entry in locked.items()} == {"gh:owner/repo": "", "gh:owner/repo@v1": "v1", "gh:owner/repo@v2": "v2"}


def test_sync_sources_optional_failure_is_skipped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(source: GitSource, target: Path) -> str:
        raise SyncError("cannot fetch https://github.com/owner/repo.git: nope")

    monkeypatch.setattr(sync_module, "materialise", fail)
    optional = GitSource(locator="owner/repo", url="https://github.com/owner/repo.git", optional=True)
    result = sync_sources([optional], tmp_path)
    assert result.commits == {}
    assert result.skipped == (("owner/repo", "cannot fetch https://github.com/owner/repo.git: nope"),)
    assert result.lock is None


def test_sync_sources_strict_failure_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(source: GitSource, target: Path) -> str:
        raise SyncError("nope")

    monkeypatch.setattr(sync_module, "materialise", fail)
    strict = GitSource(locator="owner/repo", url="https://github.com/owner/repo.git")
    optional = GitSource(locator="owner/repo", url="https://github.com/owner/repo.git", optional=True)
    with pytest.raises(SyncError, match="nope"):
        sync_sources([strict, optional], tmp_path)


def test_sync_sources_reports_a_checksum_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sync_module, "materialise", lambda source, target: "a" * 40)

    def fail(root: Path) -> str:
        raise OSError("boom")

    monkeypatch.setattr(sync_module, "content_checksum", fail)
    with pytest.raises(SyncError, match="cannot checksum"):
        sync_sources([SOURCE], tmp_path)


def test_sync_sources_locked_verifies_without_fetching(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache_root = tmp_path / "cache"
    target = source_dir(cache_root, SOURCE)
    (target / ".git").mkdir(parents=True)
    write_lock(cache_root, {SOURCE.locator: LockEntry(url=SOURCE.url, ref="", commit="a" * 40)})
    monkeypatch.setattr(sync_module.git, "head", lambda path: "a" * 40)
    monkeypatch.setattr(sync_module, "materialise", _unexpected())
    result = sync_sources([SOURCE], cache_root, locked=True)
    assert result.commits == {SOURCE.locator: "a" * 40}
    assert result.lock == cache_root / "skills.lock.toml"
    assert result.skipped == ()


def test_sync_sources_locked_skips_optional_and_refuses_strict_missing_entries(
    tmp_path: Path,
) -> None:
    optional = GitSource(locator="owner/repo", url=SOURCE.url, optional=True)
    result = sync_sources([optional], tmp_path, locked=True)
    assert result.commits == {}
    assert result.lock is None
    assert result.skipped == (("owner/repo", f"is not in {tmp_path / 'skills.lock.toml'}"),)
    with pytest.raises(SyncError, match="is not in the lock file"):
        sync_sources([SOURCE], tmp_path, locked=True)


def test_sync_sources_locked_reports_a_cache_problem(tmp_path: Path) -> None:
    write_lock(tmp_path, {SOURCE.locator: LockEntry(url=SOURCE.url, ref="", commit="a" * 40)})
    with pytest.raises(SyncError, match="is locked to aaaaaaaaaaaa but not in the cache"):
        sync_sources([SOURCE], tmp_path, locked=True)


def test_sync_sources_frozen_checks_out_the_locked_commit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache_root = tmp_path / "cache"
    lock = cache_root / "skills.lock.toml"
    checksum = "sha256:" + "c" * 64
    write_lock(cache_root, {SOURCE.locator: LockEntry(url=SOURCE.url, ref="", commit="a" * 40, checksum=checksum)})
    calls: list[tuple[str, Path, str]] = []
    monkeypatch.setattr(
        sync_module,
        "_checkout_at",
        lambda source, target, commit: calls.append((source.locator, target, commit)) or commit,
    )
    monkeypatch.setattr(sync_module, "content_checksum", lambda root: checksum)
    result = sync_sources([SOURCE], cache_root, frozen=True)
    assert result.commits == {SOURCE.locator: "a" * 40}
    assert result.lock == lock
    assert calls == [(SOURCE.locator, source_dir(cache_root, SOURCE), "a" * 40)]


def test_sync_sources_frozen_skips_optional_and_refuses_strict_missing_entries(tmp_path: Path) -> None:
    optional = GitSource(locator="owner/repo", url=SOURCE.url, optional=True)
    result = sync_sources([optional], tmp_path, frozen=True)
    assert result.commits == {}
    assert result.lock is None
    assert result.skipped == (("owner/repo", f"is not in {tmp_path / 'skills.lock.toml'}"),)
    with pytest.raises(SyncError, match="is not in the lock file"):
        sync_sources([SOURCE], tmp_path, frozen=True)


def test_sync_sources_frozen_refuses_a_mismatched_entry(tmp_path: Path) -> None:
    write_lock(tmp_path, {SOURCE.locator: LockEntry(url="https://example.com/other.git", ref="", commit="a" * 40)})
    with pytest.raises(SyncError, match="does not match its lock file entry"):
        sync_sources([SOURCE], tmp_path, frozen=True)


def test_sync_sources_frozen_requires_matching_checksums(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache_root = tmp_path / "cache"
    cache_root / "skills.lock.toml"
    monkeypatch.setattr(sync_module, "_checkout_at", lambda source, target, commit: commit)
    write_lock(cache_root, {SOURCE.locator: LockEntry(url=SOURCE.url, ref="", commit="a" * 40)})
    with pytest.raises(SyncError, match="has no checksum"):
        sync_sources([SOURCE], cache_root, frozen=True)

    checksum = "sha256:" + "c" * 64
    write_lock(cache_root, {SOURCE.locator: LockEntry(url=SOURCE.url, ref="", commit="a" * 40, checksum=checksum)})
    monkeypatch.setattr(sync_module, "content_checksum", lambda root: "sha256:" + "d" * 64)
    with pytest.raises(SyncError, match="does not match the checksum"):
        sync_sources([SOURCE], cache_root, frozen=True)

    def fail(root: Path) -> str:
        raise OSError("boom")

    monkeypatch.setattr(sync_module, "content_checksum", fail)
    with pytest.raises(SyncError, match="cannot checksum"):
        sync_sources([SOURCE], cache_root, frozen=True)


def test_ensure_cached_in_locked_mode_does_not_clone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sync_module.git, "clone", _unexpected())
    target = tmp_path / "repo"
    ensure_cached(SOURCE, target, lock_state=LockState(locked=True))
    assert not target.exists()


def test_ensure_cached_with_a_lock_entry_clones_the_locked_commit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str | None] = []
    monkeypatch.setattr(sync_module.git, "clone", lambda url, target, *, ref=None: calls.append(ref))
    state = LockState(entries={SOURCE.locator: LockEntry(url=SOURCE.url, ref="", commit="a" * 40)})
    ensure_cached(SOURCE, tmp_path / "repo", lock_state=state)
    assert calls == ["a" * 40]


def test_checkout_at_rejects_a_foreign_directory(tmp_path: Path) -> None:
    target = tmp_path / "repo"
    target.mkdir()
    with pytest.raises(SyncError, match="not a git checkout"):
        sync_module._checkout_at(SOURCE, target, "a" * 40)
    with pytest.raises(SyncError, match="not a git checkout"):
        sync_module._clone_at(SOURCE, target, "a" * 40)


def test_checkout_at_clones_a_missing_checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str | None] = []
    monkeypatch.setattr(sync_module.git, "clone", lambda url, target, *, ref=None: calls.append(ref))
    target = tmp_path / "repo"
    assert sync_module._checkout_at(SOURCE, target, "a" * 40) == "a" * 40
    assert calls == ["a" * 40]


def test_clone_at_removes_a_failed_clone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(url: str, target: Path, *, ref: str | None = None) -> None:
        (target / ".git").mkdir(parents=True)
        raise git.GitError("boom")

    monkeypatch.setattr(sync_module.git, "clone", fail)
    target = tmp_path / "repo"
    with pytest.raises(SyncError, match="cannot clone"):
        sync_module._clone_at(SOURCE, target, "a" * 40)
    assert not target.exists()


def test_checkout_at_keeps_the_same_head_and_updates_a_different_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "repo"
    (target / ".git").mkdir(parents=True)
    monkeypatch.setattr(sync_module.git, "head", lambda path: "a" * 40)
    monkeypatch.setattr(sync_module.git, "update", _unexpected())
    assert sync_module._checkout_at(SOURCE, target, "a" * 40) == "a" * 40

    monkeypatch.setattr(sync_module.git, "head", lambda path: "b" * 40)
    calls: list[str | None] = []
    monkeypatch.setattr(
        sync_module.git,
        "update",
        lambda path, *, ref=None: calls.append(ref) or "a" * 40,
    )
    assert sync_module._checkout_at(SOURCE, target, "a" * 40) == "a" * 40
    assert calls == ["a" * 40]


def _unexpected() -> object:
    def fail(*args: object, **kwargs: object) -> str:
        raise AssertionError("locked sync must not fetch")

    return fail


def test_checkout_at_reports_a_failed_update(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "repo"
    (target / ".git").mkdir(parents=True)
    monkeypatch.setattr(sync_module.git, "head", lambda path: "b" * 40)

    def fail(path: Path, *, ref: str | None = None) -> str:
        raise git.GitError("offline")

    monkeypatch.setattr(sync_module.git, "update", fail)
    with pytest.raises(SyncError, match="cannot fetch"):
        sync_module._checkout_at(SOURCE, target, "a" * 40)
