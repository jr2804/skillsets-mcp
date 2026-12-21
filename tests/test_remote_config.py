"""Backends, remote declarations, skillset sources and selection."""

from collections.abc import Callable
from pathlib import Path

import pytest

from skillsets_mcp import declaration
from skillsets_mcp.cache import source_dir
from skillsets_mcp.catalog import declaration_files, filter_skills, resolve_skillset, resolve_sources, source_root
from skillsets_mcp.config import (
    config_entries,
    config_files,
    config_paths,
    load_config,
    load_configuration,
    remote_config_files,
)
from skillsets_mcp.errors import CatalogError, ConfigError
from skillsets_mcp.sources import GitSource, LocalSource, matches, parse_source


def test_config_paths_refuses_a_remote_declaration() -> None:
    with pytest.raises(ConfigError, match="needs a cache — run skillsets-mcp sync"):
        config_paths(["gh:acme/lib"])


def test_config_entries_keeps_declaration_order(tmp_path: Path) -> None:
    local = write(tmp_path / "skillsets.toml", '[skillsets.a]\nsources = ["./skills"]\n')
    entries = config_entries(["gh:acme/one", str(local), "https://git.example.com/acme/two.git"])
    assert isinstance(entries[0], GitSource)
    assert entries[0].locator == "gh:acme/one"
    assert entries[1] == local
    assert isinstance(entries[2], GitSource)
    assert entries[2].url == "https://git.example.com/acme/two.git"


def test_load_configuration_reads_a_remote_declaration(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    target = cached(cache, "gh:acme/lib")
    write(target / "skillsets.toml", '[skillsets.remote]\nsources = ["gh:acme/other/skills"]\n')
    loaded = load_configuration(["gh:acme/lib"], cache_root=cache)
    assert set(loaded.skillsets) == {"remote"}
    assert loaded.skillsets["remote"].sources[0].locator == "gh:acme/other/skills"


def test_config_files_passes_local_files_through(tmp_path: Path) -> None:
    local = write(tmp_path / "one.toml", "")
    assert config_files([local], tmp_path / "cache") == [local]


def test_remote_config_files_reports_missing_cache_and_declaration(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    source = parse_source("gh:acme/lib", where="test", default_kind="skillsets")
    assert isinstance(source, GitSource)
    with pytest.raises(ConfigError, match="is not synced"):
        remote_config_files(source, cache)
    target = cached(cache, "gh:acme/lib")
    with pytest.raises(ConfigError, match="does not advertise a skillsets configuration"):
        remote_config_files(source, cache)
    write(target / "skillsets.toml", "")
    assert remote_config_files(source, cache) == (target / "skillsets.toml",)


def test_custom_backend_is_used_and_builtin_cannot_be_overridden(tmp_path: Path) -> None:
    custom = write(
        tmp_path / "custom.toml",
        """
[backends.mine]
url = "https://git.example.com/{repo}.git"
repo_segments = 2

[skillsets.base]
sources = ["mine:team/repo/skills"]
""",
    )
    loaded = load_config([custom])
    source = loaded.skillsets["base"].sources[0]
    assert isinstance(source, GitSource)
    assert source.url == "https://git.example.com/team/repo.git"
    assert source.subdir is None
    assert source.kind == "skills"
    override = write(
        tmp_path / "override.toml",
        """
[backends.gh]
url = "https://example.com/{repo}"
""",
    )
    with pytest.raises(ConfigError, match="built-in backend 'gh' cannot be overridden"):
        load_config([override])


def test_matches_regex_and_repository_root_fallback(tmp_path: Path) -> None:
    assert matches("3gpp-writing", ["re:^3gpp-"])
    source = parse_source("gl:group/sub/repo", where="test")
    assert isinstance(source, GitSource)
    assert source.url == "https://gitlab.com/group/sub/repo.git"
    assert source.subdir is None
    root_source = parse_source("gl:group/sub/repo//skills", where="test")
    assert isinstance(root_source, GitSource)
    assert root_source.url == "https://gitlab.com/group/sub/repo.git"
    assert root_source.subdir == "skills"
    assert root_source.from_root


def test_declaration_source_files_variants(tmp_path: Path) -> None:
    single = write(tmp_path / "single.toml", "")
    assert declaration.source_files(single, subdir=None, from_root=False) == (single,)
    root = tmp_path / "repo"
    write(root / "skillsets.toml", "")
    write(root / "skillsets" / "a.toml", "")
    write(root / "skillsets" / "b.local.toml", "")
    write(root / "skillsets" / "sub" / "c.toml", "")
    assert set(declaration.source_files(root, subdir=None, from_root=False)) == {
        root / "skillsets.toml",
        root / "skillsets" / "a.toml",
    }
    assert set(declaration.source_files(root, subdir=None, from_root=False, include_local=True)) == {
        root / "skillsets.toml",
        root / "skillsets" / "a.toml",
        root / "skillsets" / "b.local.toml",
    }
    assert declaration.source_files(root, subdir="sub", from_root=False) == (root / "skillsets" / "sub" / "c.toml",)
    assert declaration.source_files(root, subdir="a.toml", from_root=False) == (root / "skillsets" / "a.toml",)
    assert declaration.source_files(root, subdir="missing", from_root=False) == ()
    assert declaration.source_files(root, subdir="skillsets", from_root=True) == (root / "skillsets" / "a.toml",)
    assert set(declaration.source_files(root, subdir="skillsets", from_root=True, include_local=True)) == {
        root / "skillsets" / "a.toml",
        root / "skillsets" / "b.local.toml",
    }


def test_source_root_uses_from_root_and_skillset_kind(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    target = cached(cache, "gh:acme/lib")
    write(target / "skills" / "other" / "SKILL.md", "")
    source = parse_source("gh:acme/lib//skills/other", where="test")
    assert source_root(source, cache) == (target / "skills" / "other", None)
    skillset_source = parse_source({"path": "gh:acme/lib", "kind": "skillsets"}, where="test")
    assert source_root(skillset_source, cache) == (target, None)
    missing = parse_source("gh:acme/lib//skills/missing", where="test")
    with pytest.raises(CatalogError, match="has no directory 'skills/missing'"):
        source_root(missing, cache)


def test_filter_skills_no_match_is_strict_or_optional(tmp_path: Path, make_skill: Callable[..., Path]) -> None:
    make_skill("skills/one")
    root = tmp_path / "skills"
    source = parse_source({"path": str(root), "select": ["nope"]}, where="test")
    with pytest.raises(CatalogError, match="matched no skills"):
        filter_skills([], source)
    optional = parse_source({"path": str(root), "select": ["nope"], "optional": True}, where="test")
    with pytest.raises(CatalogError, match="^matched no skills$"):
        filter_skills([], optional)


def test_declaration_files_resolves_relative_local_against_base(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    write(root / "remote" / "skillsets.toml", "")
    source = parse_source({"path": "./remote", "kind": "skillsets"}, where="test")
    assert declaration_files(source, tmp_path / "cache", base=root) == (root / "remote" / "skillsets.toml",)


def test_declaration_files_local_and_git(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    single = write(tmp_path / "single.toml", "")
    local_file = parse_source({"path": str(single), "kind": "skillsets"}, where="test")
    assert isinstance(local_file, LocalSource)
    assert declaration_files(local_file, cache) == (single,)
    root = tmp_path / "repo"
    write(root / "skillsets.toml", "")
    directory = parse_source({"path": str(root), "kind": "skillsets"}, where="test")
    assert isinstance(directory, LocalSource)
    assert declaration_files(directory, cache) == (root / "skillsets.toml",)
    missing = parse_source({"path": str(tmp_path / "missing"), "kind": "skillsets"}, where="test")
    assert declaration_files(missing, cache) == ()
    git_source = parse_source("gh:acme/lib", where="test", default_kind="skillsets")
    assert declaration_files(git_source, cache) == ()
    target = cached(cache, "gh:acme/lib")
    write(target / "skillsets" / "remote.toml", "")
    assert declaration_files(git_source, cache) == (target / "skillsets" / "remote.toml",)


def test_skillset_kind_resolves_its_skillsets(
    tmp_path: Path,
    make_skill: Callable[..., Path],
) -> None:
    make_skill("remote/skills/one")
    make_skill("remote/skills/two")
    write(
        tmp_path / "remote" / "skillsets.toml",
        """
[skillsets.one]
sources = ["./skills/one"]

[skillsets.two]
sources = ["./skills/two"]
""",
    )
    config = write(tmp_path / "conf.toml", '[skillsets.top]\nsources = [{ path = "./remote", kind = "skillsets" }]\n')
    loaded = load_config([config])
    resolution = resolve_skillset(loaded, tmp_path / "cache", "top")
    assert [skill.name for skill in resolution.skills] == ["one", "two"]
    selected = write(
        tmp_path / "selected.toml",
        '[skillsets.top]\nsources = [{ path = "./remote", kind = "skillsets", select = ["one"] }]\n',
    )
    assert [skill.name for skill in resolve_skillset(load_config([selected]), tmp_path / "cache", "top").skills] == ["one"]


def test_skillset_kind_no_match_select_is_strict_or_optional(tmp_path: Path) -> None:
    root = tmp_path / "remote"
    write(root / "skillsets.toml", '[skillsets.one]\nsources = ["./skills/one"]\n')
    config = write(tmp_path / "conf.toml", '[skillsets.top]\nsources = [{ path = "./remote", kind = "skillsets", select = ["nope"] }]\n')
    with pytest.raises(CatalogError, match="matched no skillsets"):
        resolve_skillset(load_config([config]), tmp_path / "cache", "top")
    optional = write(
        tmp_path / "optional.toml",
        '[skillsets.top]\nsources = [{ path = "./remote", kind = "skillsets", select = ["nope"], optional = true }]\n',
    )
    loaded = load_config([optional])
    reports = resolve_sources(loaded.skillsets["top"], tmp_path / "cache")
    assert reports[0].skipped == "matched no skillsets"


def test_skillset_kind_missing_or_unsynced_is_strict_or_optional(tmp_path: Path) -> None:
    missing = write(
        tmp_path / "missing.toml",
        '[skillsets.top]\nsources = [{ path = "./missing", kind = "skillsets" }]\n',
    )
    with pytest.raises(CatalogError, match="does not exist"):
        resolve_skillset(load_config([missing]), tmp_path / "cache", "top")
    optional = write(
        tmp_path / "optional.toml",
        '[skillsets.top]\nsources = [{ path = "./missing", kind = "skillsets", optional = true }]\n',
    )
    reports = resolve_sources(load_config([optional]).skillsets["top"], tmp_path / "cache")
    assert reports[0].skipped is not None
    assert "does not exist" in reports[0].skipped
    unsynced = write(tmp_path / "unsynced.toml", '[skillsets.top]\nsources = ["gh:acme/lib"]\n')
    with pytest.raises(CatalogError, match="is not synced"):
        resolve_skillset(load_config([unsynced]), tmp_path / "cache", "top")
    unsynced_optional = write(
        tmp_path / "unsynced-optional.toml",
        '[skillsets.top]\nsources = [{ path = "gh:acme/lib", kind = "skillsets", optional = true }]\n',
    )
    reports = resolve_sources(load_config([unsynced_optional]).skillsets["top"], tmp_path / "cache")
    assert reports[0].skipped is not None
    assert "is not synced" in reports[0].skipped


def test_skillset_kind_without_declaration_or_broken_declaration(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    missing = write(tmp_path / "missing.toml", '[skillsets.top]\nsources = [{ path = "./empty", kind = "skillsets" }]\n')
    with pytest.raises(CatalogError, match="does not advertise a skillsets configuration"):
        resolve_skillset(load_config([missing]), tmp_path / "cache", "top")
    optional = write(
        tmp_path / "optional.toml",
        '[skillsets.top]\nsources = [{ path = "./empty", kind = "skillsets", optional = true }]\n',
    )
    reports = resolve_sources(load_config([optional]).skillsets["top"], tmp_path / "cache")
    assert reports[0].skipped is not None
    assert "does not advertise" in reports[0].skipped
    broken = tmp_path / "broken"
    write(broken / "skillsets.toml", "[skillsets.one\n")
    config = write(tmp_path / "broken.toml", '[skillsets.top]\nsources = [{ path = "./broken", kind = "skillsets" }]\n')
    with pytest.raises(CatalogError, match="source './broken'"):
        resolve_skillset(load_config([config]), tmp_path / "cache", "top")


def test_skillset_kind_cycle_is_reported(tmp_path: Path) -> None:
    loop = tmp_path / "loop"
    write(loop / "skillsets.toml", '[skillsets.loop]\nsources = [{ path = ".", kind = "skillsets" }]\n')
    config = write(tmp_path / "conf.toml", '[skillsets.top]\nsources = [{ path = "./loop", kind = "skillsets" }]\n')
    with pytest.raises(CatalogError, match="remote skillset sources form a cycle"):
        resolve_skillset(load_config([config]), tmp_path / "cache", "top")


def test_load_config_keeps_backends_available_to_sources(tmp_path: Path) -> None:
    config = write(
        tmp_path / "conf.toml",
        """
[backends.mine]
url = "https://git.example.com/{repo}.git"

[skillsets.base]
sources = ["mine:team/repo"]
""",
    )
    loaded = load_config([config])
    assert set(loaded.backends) == {"gh", "gl", "cb", "mine"}
    assert loaded.skillsets["base"].sources[0].locator == "mine:team/repo"
    bad = write(tmp_path / "bad.toml", "[backends.mine]\nurl = 1\n")
    with pytest.raises(ConfigError):
        load_config([bad])


def test_parse_source_rejects_unknown_backend_and_bad_segments() -> None:
    with pytest.raises(ConfigError, match="unknown backend"):
        parse_source("zz:owner/repo", where="test")
    with pytest.raises(ConfigError, match="invalid 'select'"):
        parse_source({"path": "./x", "select": []}, where="test")
    with pytest.raises(ConfigError, match="invalid regex"):
        parse_source({"path": "./x", "exclude": ["re:("]}, where="test")


def test_source_root_reports_relative_and_missing_local(tmp_path: Path) -> None:
    config = tmp_path / "conf.toml"
    base = tmp_path / "skills"
    base.mkdir()
    source = parse_source({"path": "./skills"}, where="test")
    assert source_root(source, tmp_path / "cache", base=config.parent) == (base, None)
    missing = parse_source({"path": "./nope"}, where="test")
    with pytest.raises(CatalogError, match="does not exist"):
        source_root(missing, tmp_path / "cache", base=config.parent)


def test_declaration_files_reads_local_variant_when_asked(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    write(root / "skillsets.toml", "")
    write(root / "skillsets.local.toml", "")
    source = parse_source({"path": str(root), "kind": "skillsets"}, where="test")
    files = declaration_files(source, tmp_path / "cache")
    assert len(files) == 2


def test_parse_source_accepts_backend_kind_override() -> None:
    source = parse_source({"path": "gh:acme/lib", "kind": "skills"}, where="test")
    assert isinstance(source, GitSource)
    assert source.locator == "gh:acme/lib"
    assert source.kind == "skills"
    with pytest.raises(ConfigError, match="kind"):
        parse_source({"path": "./x", "kind": "other"}, where="test")


def test_parse_source_gl_with_explicit_root_and_no_repo_segments() -> None:
    source = parse_source("gl:group/repo//skills/one", where="test")
    assert isinstance(source, GitSource)
    assert source.url == "https://gitlab.com/group/repo.git"
    assert source.subdir == "skills/one"


def test_parse_source_url_with_select_and_exclude() -> None:
    source = parse_source({"path": "https://example.com/org/repo.git", "select": ["a*"], "exclude": ["re:^b"]}, where="test")
    assert isinstance(source, GitSource)
    assert source.select == ("a*",)
    assert source.exclude == ("re:^b",)
    assert not matches("abc", source.exclude)


def test_parse_source_rejects_ref_on_local_table() -> None:
    with pytest.raises(ConfigError, match="local path and cannot pin a ref"):
        parse_source({"path": "./x", "ref": "v1"}, where="test")


def test_config_load_reports_unknown_backend_table_key(tmp_path: Path) -> None:
    config = write(tmp_path / "conf.toml", '[backends.mine]\nurl = "x"\nother = 1\n')
    with pytest.raises(ConfigError, match="unknown key"):
        load_config([config])


def test_load_configuration_with_remote_and_local_entries(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    target = cached(cache, "gh:acme/lib")
    write(target / "skillsets.toml", '[skillsets.remote]\nsources = ["./skills"]\n')
    local = write(tmp_path / "local.toml", '[skillsets.local]\nsources = ["./skills"]\n')
    loaded = load_configuration(["gh:acme/lib", str(local)], cache_root=cache)
    assert set(loaded.skillsets) == {"remote", "local"}


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def cached(cache: Path, locator: str) -> Path:
    source = parse_source(locator, where="test", default_kind="skillsets")
    assert isinstance(source, GitSource)
    target = source_dir(cache, source)
    (target / ".git").mkdir(parents=True, exist_ok=True)
    return target


def test_config_entries_remote_only() -> None:
    entries = config_entries(["gh:acme/one"])
    assert len(entries) == 1
    assert isinstance(entries[0], GitSource)
