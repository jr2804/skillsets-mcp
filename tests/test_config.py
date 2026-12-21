"""Tests for loading the configuration hierarchy."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from skillsets_mcp.cache import source_dir
from skillsets_mcp.config import config_entries, config_files, config_paths, discover_config, load_config, load_configuration, remote_config_files
from skillsets_mcp.errors import ConfigError
from skillsets_mcp.sources import GitSource, LocalSource, parse_source

VALID = """
[skillsets.common]
sources = ["gh:owner/repo/common"]

[skillsets.tools]
sources = [{ path = "/opt/tools", optional = true }]

[skillsets.writer]
title = "Writer"
description = "Writes things."
include = ["common", "tools"]
"""


def test_config_paths_file(tmp_path: Path) -> None:
    path = write(tmp_path / "conf.toml", VALID)
    assert config_paths([path]) == [path]


def test_config_paths_directory_includes_config_and_conf_d(tmp_path: Path) -> None:
    main = write(tmp_path / "config.toml", VALID)
    extra = write(tmp_path / "extra.toml", VALID)
    nested = write(tmp_path / "conf.d" / "10-more.toml", VALID)
    assert config_paths([tmp_path]) == [main, extra, nested]


def test_config_paths_missing(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="does not exist"):
        config_paths([tmp_path / "absent"])


def test_config_paths_empty_directory(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="no configuration found"):
        config_paths([tmp_path])


def test_config_paths_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first = write(tmp_path / "one.toml", VALID)
    second = write(tmp_path / "dir" / "two.toml", VALID)
    monkeypatch.setenv("SKILLSETS_CONFIG", os.pathsep.join((str(first), str(tmp_path / "dir"))))
    assert config_paths() == [first, second]


def test_config_paths_discovery(tmp_path: Path) -> None:
    cwd = tmp_path / "project"
    home = tmp_path / "home"
    dot_local = write(cwd / ".skillsets.local.toml", VALID)
    local = write(cwd / "skillsets.local.toml", VALID)
    dot = write(cwd / ".skillsets.toml", VALID)
    shared = write(cwd / "skillsets.toml", VALID)
    config_file = write(cwd / ".config" / "skillsets.toml", VALID)
    main = write(cwd / ".config" / "skillsets" / "config.toml", VALID)
    conf_b = write(cwd / ".config" / "skillsets" / "conf.d" / "b.toml", VALID)
    conf_a = write(cwd / ".config" / "skillsets" / "conf.d" / "a.toml", VALID)
    global_main = write(home / ".config" / "skillsets" / "config.toml", VALID)
    global_conf = write(home / ".config" / "skillsets" / "conf.d" / "x.toml", VALID)
    expected = [dot_local, local, dot, shared, config_file, main, conf_b, conf_a, global_main, global_conf]
    assert config_paths(cwd=cwd, home=home) == expected
    assert discover_config(cwd, home) == expected


def test_config_paths_use_the_home_directory_not_xdg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cwd = tmp_path / "project"
    home = tmp_path / "home"
    xdg = tmp_path / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    expected = write(home / ".config" / "skillsets" / "config.toml", VALID)
    write(xdg / "skillsets" / "config.toml", VALID)
    assert config_paths(cwd=cwd, home=home) == [expected]


def test_config_paths_discovery_honours_local_entry_variants(tmp_path: Path) -> None:
    cwd = tmp_path / "project"
    home = tmp_path / "home"
    directory = cwd / ".config" / "skillsets"
    hidden_local = write(directory / ".config.local.toml", VALID)
    local = write(directory / "config.local.toml", VALID)
    hidden = write(directory / ".config.toml", VALID)
    main = write(directory / "config.toml", VALID)
    assert config_paths(cwd=cwd, home=home) == [hidden_local, local, hidden, main]


def test_config_paths_no_configuration(tmp_path: Path) -> None:
    cwd = tmp_path / "project"
    home = tmp_path / "home"
    with pytest.raises(ConfigError, match="no configuration found — create") as excinfo:
        config_paths(cwd=cwd, home=home)
    message = str(excinfo.value)
    assert str(cwd / "skillsets.toml") in message
    assert str(home / ".config" / "skillsets" / "config.toml") in message


def test_load_config(tmp_path: Path) -> None:
    path = write(tmp_path / "conf.toml", VALID)
    config = load_config([path])
    assert set(config.skillsets) == {"common", "tools", "writer"}
    assert config.files == (path,)
    skillset = config.select()
    assert skillset.name == "writer"
    assert skillset.title == "Writer"
    assert skillset.description == "Writes things."
    assert skillset.include == ("common", "tools")
    assert skillset.path == path
    common = config.skillsets["common"].sources[0]
    assert isinstance(common, GitSource)
    assert common.subdir == "common"
    tools = config.skillsets["tools"].sources[0]
    assert isinstance(tools, LocalSource)
    assert tools.optional is True


def test_metadata_is_optional(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "[skillsets.solo]\nsources = ['gh:owner/repo']\n")
    skillset = load_config([path]).select()
    assert skillset.name == "solo"
    assert skillset.title == ""
    assert skillset.description == ""


def test_a_closer_definition_replaces_the_whole_table(tmp_path: Path) -> None:
    first = write(tmp_path / "a.toml", "[skillsets.common]\nsources = ['gh:owner/repo']\ntitle = 'From a'\n")
    second = write(tmp_path / "b.toml", "[skillsets.common]\nsources = ['gh:owner/other']\n")
    config = load_config([first, second])
    assert config.skillsets["common"].sources[0].locator == "gh:owner/repo"
    assert config.skillsets["common"].title == "From a"
    assert [(item.name, item.path) for item in config.shadowed] == [("common", second)]


def test_a_shadowed_definition_is_inert(tmp_path: Path) -> None:
    """A replaced table is never parsed further, so a broken one cannot fail the load."""
    first = write(tmp_path / "a.toml", "[skillsets.common]\nsources = ['gh:owner/repo']\n")
    second = write(tmp_path / "b.toml", "[skillsets.common]\nsources = ['gh:owner/other']\nextra = 1\n")
    config = load_config([first, second])
    assert config.skillsets["common"].sources[0].locator == "gh:owner/repo"
    assert [item.name for item in config.shadowed] == ["common"]


def test_unknown_top_level_key(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "extra = 1\n")
    with pytest.raises(ConfigError, match="unknown key"):
        load_config([path])


@pytest.mark.parametrize("text", ["[groups.g]\nsources = ['gh:owner/repo']\n", "[skillset]\nname = 'x'\n"])
def test_the_old_grammar_is_refused(tmp_path: Path, text: str) -> None:
    with pytest.raises(ConfigError, match="unknown key"):
        load_config([write(tmp_path / "a.toml", text)])


def test_skillsets_not_a_table(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", 'skillsets = "x"\n')
    with pytest.raises(ConfigError, match=r"\[skillsets\] must be a table"):
        load_config([path])


def test_skillset_not_a_table(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "skillsets = { common = 1 }\n")
    with pytest.raises(ConfigError, match="skillsets.common must be a table"):
        load_config([path])


def test_no_skillset(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "# nothing here\n")
    with pytest.raises(ConfigError, match=r"no \[skillsets\.<name>\] defined"):
        load_config([path])


def test_the_only_root_is_the_default(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "[skillsets.base]\nsources = ['gh:owner/repo']\n[skillsets.solo]\ninclude = ['base']\n")
    config = load_config([path])
    assert config.roots == ("solo",)
    assert config.select().name == "solo"


def test_several_roots_need_a_name(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "[skillsets.etsi]\nsources = ['gh:owner/repo']\n[skillsets.3gpp]\nsources = ['gh:owner/other']\n")
    config = load_config([path])
    with pytest.raises(ConfigError, match=r"several skillsets can be served \(3gpp, etsi\)"):
        config.select()
    with pytest.raises(ConfigError, match="unknown skillset 'nope'"):
        config.select("nope")


def test_unknown_skillset_lists_the_declared_ones(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "[skillsets.solo]\nsources = ['gh:owner/repo']\n")
    with pytest.raises(ConfigError, match="declared: solo"):
        load_config([path]).select("nope")


def test_skillset_unknown_key(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "[skillsets.x]\nsources = ['gh:owner/repo']\nextra = 1\n")
    with pytest.raises(ConfigError, match="skillset 'x'"):
        load_config([path])


def test_a_skillset_includes_others(tmp_path: Path) -> None:
    path = write(
        tmp_path / "a.toml",
        "[skillsets.a]\nsources = ['gh:owner/repo']\n[skillsets.b]\nsources = ['gh:owner/other']\n[skillsets.only]\ninclude = ['a']\n",
    )
    assert load_config([path]).select("only").include == ("a",)


def test_unreadable_config(tmp_path: Path) -> None:
    directory = tmp_path / "dir"
    directory.mkdir()
    with pytest.raises(ConfigError, match="cannot read"):
        load_config([directory])


def test_invalid_toml(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "nope = [")
    with pytest.raises(ConfigError, match="a.toml"):
        load_config([path])


def test_skillset_needs_sources(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "[skillsets.g]\nsources = []\n")
    with pytest.raises(ConfigError, match="'sources' must be a non-empty list"):
        load_config([path])


def test_skillset_sources_type(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", '[skillsets.g]\nsources = "x"\n')
    with pytest.raises(ConfigError, match="'sources' must be a non-empty list"):
        load_config([path])


def test_skillset_title_empty(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "[skillsets.g]\nsources = ['gh:owner/repo']\ntitle = ' '\n")
    with pytest.raises(ConfigError, match="'title' must be a non-empty string"):
        load_config([path])


def test_skillset_description_empty(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "[skillsets.g]\nsources = ['gh:owner/repo']\ndescription = ''\n")
    with pytest.raises(ConfigError, match="'description' must be a non-empty string"):
        load_config([path])


def test_include_empty(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "[skillsets.g]\nsources = ['gh:owner/repo']\ninclude = []\n")
    with pytest.raises(ConfigError, match="'include' must be a non-empty list"):
        load_config([path])


def test_include_item_type(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "[skillsets.g]\nsources = ['gh:owner/repo']\ninclude = [1]\n")
    with pytest.raises(ConfigError, match="must contain non-empty names"):
        load_config([path])


def test_include_of_an_unknown_skillset(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "[skillsets.top]\ninclude = ['nope']\n")
    with pytest.raises(ConfigError, match="includes unknown skillset"):
        load_config([path])


def test_include_twice(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "[skillsets.g]\nsources = ['gh:owner/repo']\n[skillsets.top]\ninclude = ['g', 'g']\n")
    with pytest.raises(ConfigError, match="includes 'g' twice"):
        load_config([path])


def test_a_skillset_composes_others(tmp_path: Path) -> None:
    text = "[skillsets.base]\nsources = ['gh:owner/repo']\n[skillsets.top]\ninclude = ['base']\n"
    config = load_config([write(tmp_path / "a.toml", text)])
    assert config.skillsets["top"].sources == ()
    assert config.skillsets["top"].include == ("base",)


def test_skillset_cycle(tmp_path: Path) -> None:
    text = "[skillsets.a]\ninclude = ['b']\n[skillsets.b]\ninclude = ['a']\n"
    with pytest.raises(ConfigError, match="skillsets form a cycle: a -> b -> a"):
        load_config([write(tmp_path / "a.toml", text)])


def test_skillset_needs_sources_or_include(tmp_path: Path) -> None:
    text = "[skillsets.empty]\n"
    with pytest.raises(ConfigError, match="needs 'sources', 'include', or both"):
        load_config([write(tmp_path / "a.toml", text)])


def test_a_skillset_remembers_the_file_that_declared_it(tmp_path: Path) -> None:
    """Relative local sources resolve against the declaring file, not the working directory."""
    project = tmp_path / "project"
    nested = write(project / "nested" / "conf.toml", VALID)
    path = write(project / "skillsets.toml", "[skillsets.extra]\nsources = ['./shared']\n")
    config = load_config([nested, path])
    assert config.skillsets["common"].base == nested.parent
    assert config.skillsets["extra"].base == project


def test_an_included_skillset_keeps_its_own_base(tmp_path: Path) -> None:
    base = write(tmp_path / "shared" / "conf.toml", "[skillsets.base]\nsources = ['./lib']\n")
    top = write(tmp_path / "top.toml", "[skillsets.top]\ninclude = ['base']\n")
    config = load_config([base, top])
    assert config.skillsets["base"].base == tmp_path / "shared"
    assert config.skillsets["top"].base == tmp_path


def test_basic_example() -> None:
    config = load_config([Path("examples/basic.toml")])
    assert config.select().name == "everything"
    assert config.select().include == ("local", "writing")
    assert set(config.skillsets) == {"local", "shared", "writing", "everything"}
    assert config.skillsets["writing"].include == ("shared",)


def test_composed_example() -> None:
    config = load_config([Path("examples/composed.toml")])
    assert sorted(config.skillsets) == ["core", "python", "typescript"]
    assert config.select("python").include == ("core",)
    assert config.roots == ("python", "typescript")


def test_config_paths_rejects_a_remote_source(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="configuration source gh:acme/lib needs a cache"):
        config_paths(["gh:acme/lib"], cwd=tmp_path)


def test_config_entries_mixes_remote_and_local_sources(tmp_path: Path) -> None:
    local = write(tmp_path / "conf.toml", VALID)
    entries = config_entries(["gh:acme/lib", str(local), "https://git.example/tools/skills.git"])
    assert [entry.locator if isinstance(entry, GitSource) else entry for entry in entries] == [
        "gh:acme/lib",
        local,
        "https://git.example/tools/skills.git",
    ]
    remote_only = config_entries(["gh:acme/lib"])
    assert isinstance(remote_only[0], GitSource)
    assert remote_only[0].kind == "skillsets"


def test_remote_config_files_reads_the_cached_declaration(tmp_path: Path) -> None:
    source = parse_source("gh:acme/lib", where="conf", default_kind="skillsets")
    assert isinstance(source, GitSource)
    cache = tmp_path / "cache"
    target = source_dir(cache, source)
    target.mkdir(parents=True)
    (target / ".git").mkdir()
    declaration = write(target / "skillsets" / "one.toml", VALID)
    assert remote_config_files(source, cache) == (declaration,)
    loaded = load_configuration(["gh:acme/lib"], cache_root=cache)
    assert "writer" in loaded.skillsets
    assert config_files([source], cache) == [declaration]


def test_remote_config_files_rejects_an_unsynced_or_empty_repository(tmp_path: Path) -> None:
    source = parse_source("gh:acme/lib", where="conf", default_kind="skillsets")
    assert isinstance(source, GitSource)
    cache = tmp_path / "cache"
    with pytest.raises(ConfigError, match="is not synced"):
        remote_config_files(source, cache)
    target = source_dir(cache, source)
    (target / ".git").mkdir(parents=True)
    with pytest.raises(ConfigError, match="does not advertise a skillsets configuration"):
        remote_config_files(source, cache)


def test_custom_backend_is_loaded_and_usable(tmp_path: Path) -> None:
    text = """
[backends.mine]
url = "https://git.example/{repo}.git"
repo_segments = 2

[skillsets.base]
sources = ["mine:team/repo/extra"]
"""
    loaded = load_config([write(tmp_path / "a.toml", text)])
    assert loaded.backends["mine"].url == "https://git.example/{repo}.git"
    source = loaded.skillsets["base"].sources[0]
    assert isinstance(source, GitSource)
    assert source.url == "https://git.example/team/repo.git"
    assert source.subdir == "extra"


def test_builtin_backend_cannot_be_overridden(tmp_path: Path) -> None:
    text = """
[backends.gh]
url = "https://mirror.example/{repo}.git"

[skillsets.base]
sources = ["./skills"]
"""
    with pytest.raises(ConfigError, match="built-in backend 'gh' cannot be overridden"):
        load_config([write(tmp_path / "a.toml", text)])


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path
