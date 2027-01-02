"""Tests for offline mode, content limits, checkout protection and gitlinks."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from dulwich.index import IndexEntry
from dulwich.objects import ObjectID
from dulwich.repo import Repo

from skillsets_mcp import cache, catalog, config, git, sync
from skillsets_mcp.catalog import discover_skills, source_root
from skillsets_mcp.errors import CatalogError, ConfigError, SyncError
from skillsets_mcp.sources import GitSource

WRITE = Any


class FakeEntry:
    def __init__(self, path: Path, *, symlink: bool = False) -> None:
        self.name = path.name
        self.path = str(path)
        self._symlink = symlink

    def is_symlink(self) -> bool:
        return self._symlink

    @staticmethod
    def is_dir(*, follow_symlinks: bool = True) -> bool:
        return False

    @staticmethod
    def is_file(*, follow_symlinks: bool = True) -> bool:
        return False

    @staticmethod
    def stat(*, follow_symlinks: bool = True) -> Any:
        raise AssertionError("not called")


def test_is_offline_from_flag_and_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(cache.OFFLINE_ENV, raising=False)
    assert not cache.is_offline()
    assert cache.is_offline(True)
    for value in ("", "0", "false", "no", "off"):
        monkeypatch.setenv(cache.OFFLINE_ENV, value)
        assert not cache.is_offline()
    monkeypatch.setenv(cache.OFFLINE_ENV, " YES ")
    assert cache.is_offline()


def test_protect_and_thaw_checkout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    os_with_name: Callable[[str], Any],
) -> None:
    root = tmp_path / "checkout"
    (root / ".git").mkdir(parents=True)
    (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    file = root / "SKILL.md"
    file.write_text("body", encoding="utf-8")
    link = root / "link"
    link.write_text("link body", encoding="utf-8")

    monkeypatch.setattr(cache, "os", os_with_name("posix"))
    cache.protect_checkout(root)
    assert not (file.stat().st_mode & 0o200)

    original = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda self: self.name == "link" or original(self))
    cache.protect_checkout(root)
    cache.thaw_checkout(root)
    monkeypatch.setattr(Path, "is_symlink", original)
    assert file.stat().st_mode & 0o200
    assert (root / ".git" / "HEAD").exists()

    monkeypatch.setattr(cache, "os", os_with_name("nt"))
    file.chmod(0o400)
    cache.protect_checkout(root)
    cache.thaw_checkout(root)
    assert not (file.stat().st_mode & 0o200)
    file.chmod(0o600)


def test_source_root_offline_missing_strict_and_optional(tmp_path: Path) -> None:
    missing = git_source()
    with pytest.raises(CatalogError, match="offline: cache is missing"):
        source_root(missing, tmp_path / "cache", offline=True)
    optional = git_source(optional=True)
    root, reason = source_root(optional, tmp_path / "cache", offline=True)
    assert root is None
    assert reason is not None
    assert reason.startswith("offline: cache is missing")


def test_discover_enforces_scan_entry_limit(tmp_path: Path, make_skill: WRITE, monkeypatch: pytest.MonkeyPatch) -> None:
    make_skill("root/a")
    make_skill("root/b")
    monkeypatch.setattr(catalog, "MAX_SCAN_ENTRIES", 1)
    with pytest.raises(CatalogError, match="more than 1 entries"):
        discover_skills(tmp_path / "root")


def test_discover_enforces_skill_entry_limit(tmp_path: Path, make_skill: WRITE, monkeypatch: pytest.MonkeyPatch) -> None:
    skill = make_skill("skill", files={"extra.txt": "x"})
    monkeypatch.setattr(catalog, "MAX_SKILL_ENTRIES", 1)
    with pytest.raises(CatalogError, match="has more than 1 entries"):
        discover_skills(skill)


def test_discover_enforces_file_and_total_size_limits(tmp_path: Path, make_skill: WRITE, monkeypatch: pytest.MonkeyPatch) -> None:
    skill = make_skill("skill")
    monkeypatch.setattr(catalog, "MAX_SKILL_FILE_BYTES", 1)
    with pytest.raises(CatalogError, match="limit 1 bytes per file"):
        discover_skills(skill)

    monkeypatch.setattr(catalog, "MAX_SKILL_FILE_BYTES", 1_000_000)
    monkeypatch.setattr(catalog, "MAX_SKILL_BYTES", 1)
    with pytest.raises(CatalogError, match="limit 1 bytes per skill"):
        discover_skills(skill)


def test_discover_reports_unreadable_skill_directory(tmp_path: Path, make_skill: WRITE, monkeypatch: pytest.MonkeyPatch) -> None:
    skill = make_skill("skill")

    def fail(path: object) -> Any:
        raise PermissionError("denied")

    monkeypatch.setattr(catalog.os, "scandir", fail)
    with pytest.raises(CatalogError, match="cannot read skill directory"):
        discover_skills(skill)


def test_validate_skill_rejects_escaping_directory(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    with pytest.raises(CatalogError, match="escapes the source root"):
        catalog._validate_skill(outside, root, None)


def test_validate_skill_symlinks(tmp_path: Path, make_skill: WRITE, monkeypatch: pytest.MonkeyPatch) -> None:
    skill = make_skill("root/skill")
    root = tmp_path / "root"
    outside = tmp_path / "outside.txt"
    outside.write_text("x", encoding="utf-8")

    monkeypatch.setattr(catalog.os, "scandir", lambda path: iter([FakeEntry(skill / "inside", symlink=True)]))
    catalog._validate_skill(skill, root, None)

    monkeypatch.setattr(catalog.os, "scandir", lambda path: iter([FakeEntry(outside, symlink=True)]))
    with pytest.raises(CatalogError, match="points outside the source root"):
        catalog._validate_skill(skill, root, None)


def test_validate_skill_refuses_gitlinks(tmp_path: Path, make_skill: WRITE, monkeypatch: pytest.MonkeyPatch) -> None:
    skill = make_skill("root/skill")
    root = tmp_path / "root"
    (skill / "sub").mkdir()
    monkeypatch.setattr(catalog, "_submodules", lambda path: (skill / "sub",))
    with pytest.raises(CatalogError, match="submodule/gitlink"):
        catalog._validate_skill(skill, root, None)


def test_submodules_ignores_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(catalog.git, "repo_root", lambda path: tmp_path)
    monkeypatch.setattr(catalog.git, "submodule_paths", lambda root: (_ for _ in ()).throw(git.GitError("bad")))
    assert catalog._submodules(tmp_path) == ()


def test_git_submodule_paths_reads_index_entries(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    repo = Repo.init(str(root))
    index = repo.open_index()
    index[b"sub"] = IndexEntry(0, 0, 0, 0, 0o160000, 0, 0, 0, ObjectID(b"a" * 40))
    index[b"file"] = IndexEntry(0, 0, 0, 0, 0o100644, 0, 0, 0, ObjectID(b"b" * 40))
    index.write()
    repo.close()
    assert git.submodule_paths(root) == ("sub",)
    with pytest.raises(git.GitError):
        git.submodule_paths(tmp_path / "missing")


def test_sync_offline_reports_missing_and_skipped(tmp_path: Path) -> None:
    strict = git_source()
    with pytest.raises(SyncError, match="offline: cache is missing"):
        sync.sync_sources([strict], tmp_path / "cache", offline=True)

    optional = git_source(optional=True)
    result = sync.sync_sources([optional], tmp_path / "cache", offline=True)
    assert result.commits == {}
    assert result.lock is None
    assert result.skipped
    assert result.skipped[0][0] == optional.locator
    assert result.skipped[0][1].startswith("offline: cache is missing")


def test_sync_offline_uses_existing_checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = git_source()
    cache_root = tmp_path / "cache"
    target = cache.source_dir(cache_root, source)
    (target / ".git").mkdir(parents=True)
    (target / "SKILL.md").write_text("body", encoding="utf-8")
    monkeypatch.setattr(sync.git, "head", lambda path: "a" * 40)
    monkeypatch.setattr(sync, "content_checksum", lambda path: "sha256:abc")
    result = sync.sync_sources([source], cache_root, offline=True)
    assert result.commits == {source.locator: "a" * 40}
    assert result.lock is None


def test_sync_offline_reports_unreadable_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = git_source()
    cache_root = tmp_path / "cache"
    target = cache.source_dir(cache_root, source)
    (target / ".git").mkdir(parents=True)
    monkeypatch.setattr(sync.git, "head", lambda path: (_ for _ in ()).throw(git.GitError("bad")))
    with pytest.raises(SyncError, match="cannot read"):
        sync.sync_sources([source], cache_root, offline=True)


def test_ensure_cached_offline_missing(tmp_path: Path) -> None:
    source = git_source()
    with pytest.raises(SyncError, match="offline: cache is missing"):
        sync.ensure_cached(source, tmp_path / "cache" / "target", offline=True)


def test_remote_configuration_offline_missing(tmp_path: Path) -> None:
    source = git_source(kind="skillsets")
    with pytest.raises(ConfigError, match="offline: cache is missing"):
        config.remote_config_files(source, tmp_path / "cache", offline=True)


def git_source(**kwargs: Any) -> GitSource:
    values: dict[str, Any] = {"locator": "gh:acme/lib", "url": "https://github.com/acme/lib.git"}
    values.update(kwargs)
    return GitSource(**values)
