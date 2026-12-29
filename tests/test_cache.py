"""Tests for the cache layout and lock file."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from skillsets_mcp import cache, git
from skillsets_mcp.cache import (
    LockEntry,
    LockState,
    content_checksum,
    is_locked,
    read_lock,
    resolve_cache,
    resolve_lock,
    source_dir,
    write_lock,
)
from skillsets_mcp.errors import ConfigError
from skillsets_mcp.sources import GitSource


def test_resolve_cache_option(tmp_path: Path) -> None:
    assert resolve_cache(tmp_path / "cache") == tmp_path / "cache"


def test_resolve_cache_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SKILLSETS_CACHE", str(tmp_path / "from-env"))
    assert resolve_cache() == tmp_path / "from-env"


def test_resolve_cache_default(fake_home: Path) -> None:
    assert resolve_cache() == fake_home / ".cache" / "skillsets"


def test_source_dir_is_stable(tmp_path: Path) -> None:
    source = GitSource(locator="owner/repo/skills/x", url="https://github.com/owner/repo.git", subdir="skills/x")
    first = source_dir(tmp_path, source)
    assert first == source_dir(tmp_path, source)
    assert first.name.startswith("github.com-owner-repo-")
    assert len(first.name.rsplit("-", 1)[1]) == 8


def test_source_dir_ref_changes_the_directory(tmp_path: Path) -> None:
    plain = GitSource(locator="owner/repo", url="https://github.com/owner/repo.git")
    pinned = GitSource(locator="owner/repo@v1", url="https://github.com/owner/repo.git", ref="v1")
    assert source_dir(tmp_path, plain) != source_dir(tmp_path, pinned)


def test_source_dir_scp_and_file_urls(tmp_path: Path) -> None:
    scp = source_dir(tmp_path, GitSource(locator="x", url="git@host:owner/repo.git"))
    assert scp.name.startswith("host-owner-repo-")
    local_file = source_dir(tmp_path, GitSource(locator="y", url="file:///srv/repo"))
    assert local_file.name.startswith("srv-repo-")


def test_write_lock(tmp_path: Path) -> None:
    path = write_lock(
        tmp_path / "cache",
        {
            "owner/repo": LockEntry(url="https://github.com/owner/repo.git", ref="", commit="a" * 40),
            "simple": LockEntry(url="https://example.com/x", ref="v1", commit="b" * 40),
        },
    )
    assert path == tmp_path / "cache" / "skills.lock.toml"
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    assert data["version"] == 1
    assert data["sources"]["owner/repo"]["commit"] == "a" * 40
    assert data["sources"]["simple"]["ref"] == "v1"
    assert "\r\n" not in path.read_text(encoding="utf-8")


def test_url_with_user_info(tmp_path: Path) -> None:
    source = GitSource(locator="https://user@example.com/group/repo", url="https://user@example.com/group/repo.git")

    assert source_dir(tmp_path, source).name.startswith("example.com-group-repo-")


def test_resolve_lock_option_env_and_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache_root = tmp_path / "cache"
    assert resolve_lock(cache_root, tmp_path / "chosen.toml") == tmp_path / "chosen.toml"
    monkeypatch.setenv("SKILLSETS_LOCK", str(tmp_path / "env.toml"))
    assert resolve_lock(cache_root) == tmp_path / "env.toml"
    monkeypatch.delenv("SKILLSETS_LOCK")
    assert resolve_lock(cache_root) == cache_root / "skills.lock.toml"


@pytest.mark.parametrize(
    ("flag", "value", "expected"),
    [
        (True, "", True),
        (False, "", False),
        (False, "1", True),
        (False, "yes", True),
        (False, "0", False),
        (False, "false", False),
        (False, "no", False),
        (False, "off", False),
    ],
)
def test_is_locked_reads_the_flag_and_environment(monkeypatch: pytest.MonkeyPatch, flag: bool, value: str, expected: bool) -> None:
    monkeypatch.setenv("SKILLSETS_LOCKED", value)
    assert is_locked(flag) is expected


def test_content_checksum_is_stable_and_ignores_git_metadata(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    (root / "nested").mkdir(parents=True)
    (root / ".git").mkdir()
    (root / "a.txt").write_text("one", encoding="utf-8")
    (root / "nested" / "b.txt").write_text("two", encoding="utf-8")
    (root / ".git" / "config").write_text("ignored", encoding="utf-8")
    first = content_checksum(root)
    assert first.startswith("sha256:")
    (root / ".git" / "config").write_text("changed", encoding="utf-8")
    assert content_checksum(root) == first
    (root / "a.txt").write_text("changed", encoding="utf-8")
    assert content_checksum(root) != first


def test_read_lock_round_trip_and_missing_file(tmp_path: Path) -> None:
    cache_root = tmp_path / "cache"
    assert read_lock(cache_root) == {}
    lock = cache_root / "custom.lock.toml"
    write_lock(
        cache_root,
        {"owner/repo": LockEntry(url="https://example.com/r.git", ref="", commit="a" * 40, checksum="sha256:" + "b" * 64)},
        path=lock,
    )
    entries = read_lock(cache_root, path=lock)
    assert entries["owner/repo"].checksum == "sha256:" + "b" * 64


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("not [ toml", "skills.lock.toml"),
        ("version = 1\nextra = true\n", "unknown key"),
        ("version = 2\n", "unsupported lock version"),
        ("version = 1\nsources = 3\n", "'sources' must be a table"),
        ("version = 1\n[sources]\nx = 1\n", "must be a table"),
        (
            'version = 1\n[sources.x]\nurl = "u"\nref = ""\ncommit = "c"\nextra = 1\n',
            "unknown key",
        ),
        ('version = 1\n[sources.x]\nurl = 1\nref = ""\ncommit = "c"\n', "must be a string"),
        (
            'version = 1\n[sources.x]\nurl = "u"\nref = ""\ncommit = "c"\nchecksum = "bad"\n',
            "checksum",
        ),
    ],
)
def test_read_lock_rejects_malformed_lock_files(tmp_path: Path, text: str, message: str) -> None:
    lock = tmp_path / "skills.lock.toml"
    lock.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match=message):
        read_lock(tmp_path)


def test_read_lock_reports_unreadable_file_and_non_mapping_document(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    directory = tmp_path / "skills.lock.toml"
    directory.mkdir()
    with pytest.raises(ConfigError, match="cannot read"):
        read_lock(tmp_path)

    directory.rmdir()
    (tmp_path / "skills.lock.toml").write_text("version = 1\n", encoding="utf-8")
    monkeypatch.setattr(cache.tomllib, "loads", lambda text: [])
    with pytest.raises(ConfigError, match="invalid lock file"):
        read_lock(tmp_path)


def test_lock_state_problem_missing_entries_and_mismatches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = _source()
    assert LockState().problem(source, tmp_path) is None
    assert LockState(locked=True).problem(_source(optional=True), tmp_path) is None
    lock = tmp_path / "skills.lock.toml"
    message = LockState(locked=True, path=lock).problem(source, tmp_path)
    assert message is not None
    assert str(lock) in message
    assert "not in the lock file" in message
    no_path = LockState(locked=True).problem(source, tmp_path)
    assert no_path is not None
    assert "not in the lock file" in no_path
    assert str(lock) not in no_path

    wrong = LockEntry(url="https://example.com/other.git", ref="", commit="a" * 40)
    state = LockState(entries={source.locator: wrong}, locked=True)
    assert "does not match its lock file entry" in (state.problem(source, tmp_path) or "")

    cache_root = tmp_path / "cache"
    target = source_dir(cache_root, source)
    entry = LockEntry(url=source.url, ref="", commit="a" * 40)
    state = LockState(entries={source.locator: entry}, locked=True)
    assert "not in the cache" in (state.problem(source, cache_root) or "")

    (target / ".git").mkdir(parents=True)
    (target / "a.txt").write_text("one", encoding="utf-8")
    monkeypatch.setattr(cache.git, "head", lambda path: "b" * 40)
    assert "in the cache is at bbbbbbbbbbbb" in (state.problem(source, cache_root) or "")

    def broken(path: Path) -> str:
        raise git.GitError("broken")

    monkeypatch.setattr(cache.git, "head", broken)
    assert "cannot be read from the cache" in (state.problem(source, cache_root) or "")
    monkeypatch.setattr(cache.git, "head", lambda path: "a" * 40)
    assert state.problem(source, cache_root) is None

    checksum = content_checksum(target)
    good = LockState(entries={source.locator: LockEntry(url=source.url, ref="", commit="a" * 40, checksum=checksum)}, locked=True)
    assert good.problem(source, cache_root) is None
    bad = LockState(
        entries={source.locator: LockEntry(url=source.url, ref="", commit="a" * 40, checksum="sha256:" + "0" * 64)},
        locked=True,
    )
    assert "does not match the lock file checksum" in (bad.problem(source, cache_root) or "")

    def fail_checksum(root: Path) -> str:
        raise OSError("boom")

    monkeypatch.setattr(cache, "content_checksum", fail_checksum)
    assert "cannot be checksummed" in (good.problem(source, cache_root) or "")


def _source(optional: bool = False) -> GitSource:
    return GitSource(locator="owner/repo", url="https://example.com/r.git", optional=optional)
