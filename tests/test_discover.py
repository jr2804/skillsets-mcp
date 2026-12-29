"""Tests for repository discovery, inspection and repo-source expansion."""

from __future__ import annotations

import contextlib
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from dulwich import porcelain

from skillsets_mcp import discover
from skillsets_mcp.cache import LockState, source_dir
from skillsets_mcp.errors import CatalogError, ConfigError
from skillsets_mcp.sources import GitSource, SkillSource
from skillsets_mcp.sources import parse_source as _parse_source

AUTHOR = b"Test <test@example.com>"


def test_search_skills_finds_repo_wide_skills_skipping_nested_dot_and_symlinks(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    write_skill(repo / "alpha")
    write_skill(repo / "outer")
    write_skill(repo / "outer" / "inner")
    write_skill(repo / "extra" / "nested" / "beta")
    write_skill(repo / "extra" / "root")
    write_skill(repo / ".hidden" / "secret")
    outside = tmp_path / "outside"
    write_skill(outside / "linked")
    repo.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        (repo / "link").symlink_to(outside, target_is_directory=True)

    found = discover.search_skills(repo)

    rels = [path.relative_to(repo).as_posix() for path in found]
    expected = ["alpha", "outer", "extra/root", "extra/nested/beta"]
    if (repo / "link").is_symlink():
        assert rels == expected
    else:
        assert set(rels) >= set(expected)


def test_search_skills_root_skill_and_duplicate_names(tmp_path: Path) -> None:
    single = write_skill(tmp_path / "single")
    assert discover.search_skills(single) == [single]

    duplicate = tmp_path / "duplicate"
    write_skill(duplicate / "a" / "same")
    write_skill(duplicate / "b" / "same")
    with pytest.raises(CatalogError, match="duplicate skill directory name 'same'"):
        discover.search_skills(duplicate)


def test_search_skills_enforces_limits_and_validates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    many = tmp_path / "many"
    many.mkdir()
    for index in range(4):
        (many / f"dir{index}").mkdir()
    monkeypatch.setattr(discover.catalog, "MAX_SCAN_ENTRIES", 2)
    with pytest.raises(CatalogError, match="more than 2 entries"):
        discover.search_skills(many)

    monkeypatch.setattr(discover.catalog, "MAX_SCAN_ENTRIES", 1024)
    big = tmp_path / "big"
    write_skill(big)
    (big / "big.txt").write_text("x" * 10, encoding="utf-8")
    monkeypatch.setattr(discover.catalog, "MAX_SKILL_FILE_BYTES", 3)
    source = parse(str(big))
    with pytest.raises(CatalogError, match="limit"):
        discover.search_skills(big, source=source)


def test_discover_repo_skills_loads_and_filters(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    write_skill(repo / "skills" / "alpha")
    write_skill(repo / "extra" / "beta")

    all_skills = discover.discover_repo_skills(repo)
    assert [skill.name for skill in all_skills] == ["beta", "alpha"]

    source = parse({"path": str(repo), "select": ["beta"]})
    selected = discover.discover_repo_skills(repo, source=source)
    assert [skill.name for skill in selected] == ["beta"]


def test_inspect_local_skills_and_repo_wide(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    write_skill(repo / "skills" / "alpha")
    write_skill(repo / "deep" / "a" / "b" / "c" / "gamma")
    write_skill(repo / "extra" / "beta")
    cache = tmp_path / "cache"
    source = parse(str(repo))

    container = parse(str(repo / "skills"))
    normal = discover.inspect_source(container, cache)
    assert normal.root == repo / "skills"
    assert [item.name for item in normal.skills] == ["alpha"]
    assert normal.skills[0].path == "alpha"

    normal_repo = discover.inspect_source(source, cache)
    assert normal_repo.root == repo
    assert [item.name for item in normal_repo.skills] == ["beta", "alpha"]

    everywhere = discover.inspect_source(source, cache, all_=True)
    assert everywhere.root == repo
    assert [item.name for item in everywhere.skills] == ["beta", "alpha", "gamma"]
    assert {item.path for item in everywhere.skills} == {"skills/alpha", "extra/beta", "deep/a/b/c/gamma"}

    relative = parse("./repo")
    by_base = discover.inspect_source(relative, cache, all_=True, base=tmp_path)
    assert by_base.root == repo

    root_skill = write_skill(tmp_path / "root-skill")
    root_source = parse(str(root_skill))
    single = discover.inspect_source(root_source, cache)
    assert [item.path for item in single.skills] == ["."]


def test_inspect_optional_and_missing_local_skills(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    optional = parse({"path": "./missing", "optional": True})
    skipped = discover.inspect_source(optional, cache, base=tmp_path)
    assert skipped.root is None
    assert skipped.skipped[0][0] == "./missing"
    assert skipped.skipped[0][1].startswith("does not exist:")

    missing = parse("./missing")
    with pytest.raises(CatalogError, match="does not exist"):
        discover.inspect_source(missing, cache, base=tmp_path)

    with pytest.raises(CatalogError, match="does not exist"):
        discover.inspect_source(missing, cache, all_=True, base=tmp_path)

    no_match = parse({"path": str(write_skill(tmp_path / "one")), "optional": True, "select": ["nope"]})
    no_match_result = discover.inspect_source(no_match, cache)
    assert no_match_result.root is None
    assert no_match_result.skipped[0][1] == "matched no skills"

    repo = tmp_path / "repo2"
    write_skill(repo / "skills" / "alpha")
    not_all_skillsets = parse({"path": str(repo), "kind": "skillsets"})
    with pytest.raises(ConfigError, match="--all only applies to skill sources"):
        discover.inspect_source(not_all_skillsets, cache, all_=True)


def test_inspect_git_skills_uses_cache_lock_and_offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = tmp_path / "cache"
    source = as_git(parse("gh:acme/lib/skills"))
    lock = LockState(entries={}, locked=True, path=tmp_path / "skills.lock.toml")
    with pytest.raises(CatalogError, match="is not in the lock file"):
        discover.inspect_source(source, cache, lock=lock)
    with pytest.raises(CatalogError, match="offline: cache is missing"):
        discover.inspect_source(source, cache, offline=True)

    target = source_dir(cache, source)
    (target / ".git").mkdir(parents=True)
    write_skill(target / "skills" / "alpha")
    found = discover.inspect_source(source, cache)
    assert [item.name for item in found.skills] == ["alpha"]
    everywhere = discover.inspect_source(source, cache, all_=True)
    assert everywhere.root == target
    assert [item.path for item in everywhere.skills] == ["skills/alpha"]

    cold = parse("gh:acme/cold")
    calls: list[str] = []

    def fake_ensure(item: object, destination: Path, *, lock_state: object = None, offline: bool = False) -> None:
        calls.append(str(destination))
        (destination / ".git").mkdir(parents=True)
        write_skill(destination / "skills" / "cold")

    monkeypatch.setattr(discover, "ensure_cached", fake_ensure)
    cloned = discover.inspect_source(cold, cache)
    assert calls
    assert [item.name for item in cloned.skills] == ["cold"]


def test_inspect_local_skillsets_and_filters(tmp_path: Path) -> None:
    config = tmp_path / "remote.toml"
    config.write_text(
        '[skillsets.base]\nsources = ["gh:acme/lib/skills/x"]\n\n'
        '[skillsets.demo]\ntitle = "Demo"\ndescription = "Demo desc."\n'
        'include = ["base"]\nsources = ["gh:acme/lib/skills/y"]\n',
        encoding="utf-8",
        newline="\n",
    )
    cache = tmp_path / "cache"

    source = parse({"path": str(config), "kind": "skillsets"})
    result = discover.inspect_source(source, cache)
    assert result.root == config
    assert result.config_files == (config,)
    assert [item.name for item in result.skillsets] == ["base", "demo"]
    base, demo = result.skillsets
    assert base.title == ""
    assert base.include == ()
    assert base.skillsets == ("base",)
    assert demo.title == "Demo"
    assert demo.description == "Demo desc."
    assert demo.include == ("base",)
    assert demo.skillsets == ("base", "demo")

    selected = parse({"path": str(config), "kind": "skillsets", "select": ["demo"]})
    assert [item.name for item in discover.inspect_source(selected, cache).skillsets] == ["demo"]

    no_match = parse({"path": str(config), "kind": "skillsets", "select": ["nope"]})
    with pytest.raises(CatalogError, match="matched no skillsets"):
        discover.inspect_source(no_match, cache)

    empty = tmp_path / "empty"
    empty.mkdir()
    no_files = parse({"path": str(empty), "kind": "skillsets"})
    with pytest.raises(CatalogError, match="does not advertise a skillsets configuration"):
        discover.inspect_source(no_files, cache)

    broken = tmp_path / "broken.toml"
    broken.write_text("broken = [", encoding="utf-8")
    broken_source = parse({"path": str(broken), "kind": "skillsets"})
    with pytest.raises(CatalogError, match="does not advertise|source"):
        discover.inspect_source(broken_source, cache)

    bad_table = tmp_path / "bad.toml"
    bad_table.write_text("nonsense = 1\n", encoding="utf-8")
    bad_source = parse({"path": str(bad_table), "kind": "skillsets"})
    with pytest.raises(CatalogError, match="source"):
        discover.inspect_source(bad_source, cache)

    missing = parse({"path": str(tmp_path / "missing"), "kind": "skillsets"})
    with pytest.raises(CatalogError, match="does not exist"):
        discover.inspect_source(missing, cache)

    optional_missing = parse({"path": str(tmp_path / "missing"), "kind": "skillsets", "optional": True})
    skipped = discover.inspect_source(optional_missing, cache)
    assert skipped.root is None
    assert skipped.skipped[0][0] == optional_missing.locator
    assert skipped.skipped[0][1].startswith("does not exist:")


def test_inspect_git_skillsets(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    source = as_git(parse({"path": "gh:acme/lib", "kind": "skillsets"}))
    target = source_dir(cache, source)
    (target / ".git").mkdir(parents=True)
    config = target / "skillsets" / "demo.toml"
    config.parent.mkdir(parents=True)
    config.write_text('[skillsets.demo]\nsources = ["gh:acme/lib/skills/x"]\n', encoding="utf-8", newline="\n")
    result = discover.inspect_source(source, cache)
    assert result.root == target
    assert result.config_files == (config,)
    assert [item.name for item in result.skillsets] == ["demo"]


def test_repo_sources_local_relative_to_config_and_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo"
    write_skill(repo / "skills" / "alpha")
    write_skill(repo / "extra" / "beta")
    cache = tmp_path / "cache"
    source = parse("./repo")

    specs = discover.repo_sources(source, cache_root=cache, base=tmp_path, cwd=tmp_path)
    assert specs == ["./repo/extra/beta", "./repo/skills/alpha"]

    nested_config = tmp_path / "conf"
    nested_config.mkdir()
    from_conf = discover.repo_sources(source, cache_root=cache, base=nested_config, cwd=tmp_path)
    assert from_conf == ["../repo/extra/beta", "../repo/skills/alpha"]

    monkeypatch.chdir(tmp_path)
    from_cwd = discover.repo_sources(parse("./repo"), cache_root=cache, base=None, cwd=None)
    assert from_cwd == ["./repo/extra/beta", "./repo/skills/alpha"]

    selected = discover.repo_sources(
        parse({"path": "./repo", "select": ["alpha"]}),
        cache_root=cache,
        base=tmp_path,
        cwd=tmp_path,
    )
    assert selected == ["./repo/skills/alpha"]

    with pytest.raises(CatalogError, match="matched no skills"):
        discover.repo_sources(parse({"path": "./repo", "select": ["nope"]}), cache_root=cache, base=tmp_path, cwd=tmp_path)

    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(CatalogError, match="has no skills"):
        discover.repo_sources(parse(str(empty)), cache_root=cache, cwd=tmp_path)
    with pytest.raises(CatalogError, match="does not exist"):
        discover.repo_sources(parse(str(tmp_path / "missing")), cache_root=cache, cwd=tmp_path)

    root_skill = write_skill(tmp_path / "single")
    assert discover.repo_sources(parse(str(root_skill)), cache_root=cache, base=root_skill) == ["."]


@pytest.mark.parametrize(
    ("spec", "match"),
    [
        ({"path": "./repo", "kind": "skillsets"}, "--all only applies to skill sources"),
        ({"path": "./repo", "optional": True}, "--all cannot be combined"),
        ({"path": "./repo", "omit": ["x"]}, "--all cannot be combined"),
        ({"path": "./repo", "frontmatter": {"x": "y"}}, "--all cannot be combined"),
        ({"path": "./repo", "frontmatter_remove": ["x"]}, "--all cannot be combined"),
        ({"path": "./repo", "patches": ["p.diff"]}, "--all cannot be combined"),
    ],
)
def test_repo_sources_refuses_incompatible_options(tmp_path: Path, spec: dict[str, object], match: str) -> None:
    source = parse(spec)
    with pytest.raises(ConfigError, match=match):
        discover.repo_sources(source, cache_root=tmp_path / "cache", base=tmp_path, cwd=tmp_path)


def test_repo_sources_git_backend_and_url_locators(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = tmp_path / "cache"
    source, _target, commit = seed_git_skills(cache, "gh:acme/lib", ["skills/alpha", "extra/beta"])
    assert isinstance(source, discover.GitSource)
    specs = discover.repo_sources(source, cache_root=cache, cwd=tmp_path)
    assert specs == [
        f"gh:acme/lib//extra/beta@{commit}",
        f"gh:acme/lib//skills/alpha@{commit}",
    ]

    monkeypatch.setattr(
        discover.catalog,
        "load_skill_directories",
        lambda *args, **kwargs: [SimpleNamespace(name="root", description="Root skill.", files={})],
    )
    root_source, _root_target, root_commit = seed_git_skills(cache, "gh:acme/root", [""])
    root_specs = discover.repo_sources(root_source, cache_root=cache, cwd=tmp_path)
    assert root_specs == [f"gh:acme/root//@{root_commit}"]
    parsed_root = _parse_source(root_specs[0], where="test")
    assert isinstance(parsed_root, GitSource)
    assert parsed_root.from_root is True
    assert parsed_root.subdir is None
    assert parsed_root.locator == root_specs[0]

    url_source, _url_target, url_commit = seed_git_skills(cache, "https://example.com/acme/lib", ["skills/alpha"])
    assert isinstance(url_source, GitSource)
    url_specs = discover.repo_sources(url_source, cache_root=cache, cwd=tmp_path)
    assert url_specs == [f"https://example.com/acme/lib/tree/{url_commit}/skills/alpha"]

    url_root_source, _url_root_target, url_root_commit = seed_git_skills(cache, "https://example.com/acme/root", [""])
    url_root_specs = discover.repo_sources(url_root_source, cache_root=cache, cwd=tmp_path)
    assert url_root_specs == [f"https://example.com/acme/root/tree/{url_root_commit}/."]
    parsed_url_root = _parse_source(url_root_specs[0], where="test")
    assert isinstance(parsed_url_root, GitSource)
    assert parsed_url_root.from_root is True
    assert parsed_url_root.subdir is None


def seed_git_skills(cache: Path, locator: str, rels: list[str]) -> tuple[GitSource, Path, str]:
    source = as_git(parse(locator))
    target = source_dir(cache, source)
    commit = init_git(target, rels)
    return source, target, commit


def init_git(root: Path, rels: list[str]) -> str:
    root.mkdir(parents=True, exist_ok=True)
    for rel in rels:
        if rel:
            write_skill(root / rel)
        else:
            write_skill(root, name="root")
    repo = porcelain.init(str(root))
    paths = [path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file() and ".git" not in path.parts]
    if paths:
        porcelain.add(repo, paths=paths)
    return porcelain.commit(repo, message=b"init", author=AUTHOR, committer=AUTHOR).decode()


def test_repo_sources_git_unreadable_head_and_locator_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = tmp_path / "cache"
    bad = as_git(parse("gh:acme/bad"))
    target = source_dir(cache, bad)
    (target / ".git").mkdir(parents=True)
    write_skill(target / "skills" / "x")
    with pytest.raises(ConfigError, match="cannot read"):
        discover.repo_sources(bad, cache_root=cache, cwd=tmp_path)

    repo = tmp_path / "repo"
    write_skill(repo / "skills" / "alpha")
    source = parse(str(repo))
    monkeypatch.setattr(discover.os.path, "relpath", lambda *args, **kwargs: (_ for _ in ()).throw(ValueError("different drive")))
    specs = discover.repo_sources(source, cache_root=cache, base=tmp_path, cwd=tmp_path)
    assert specs == [(repo / "skills" / "alpha").resolve().as_posix()]


def parse(spec: str | Mapping[str, Any]) -> SkillSource:
    return _parse_source(spec, where="test")


def as_git(source: SkillSource) -> GitSource:
    assert isinstance(source, GitSource)
    return source


def write_skill(folder: Path, description: str = "A test skill.", name: str | None = None) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    skill_name = name or folder.name
    (folder / "SKILL.md").write_text(
        f"---\nname: {skill_name}\ndescription: {description}\n---\n\n# {skill_name}\n",
        encoding="utf-8",
        newline="\n",
    )
    return folder
