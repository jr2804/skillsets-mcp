"""Tests for loading the configuration hierarchy."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from skillsets_mcp.config import config_paths, discover_config, load_config
from skillsets_mcp.errors import ConfigError
from skillsets_mcp.sources import GitSource, LocalSource

VALID = """
[groups.common]
sources = ["owner/repo/skills/common"]

[groups.tools]
sources = [{ path = "/opt/tools", optional = true }]

[skillset]
name = "writer"
title = "Writer"
description = "Writes things."
groups = ["common", "tools"]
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
    assert set(config.groups) == {"common", "tools"}
    assert config.files == (path,)
    skillset = config.skillset
    assert skillset.name == "writer"
    assert skillset.title == "Writer"
    assert skillset.groups == ("common", "tools")
    assert skillset.path == path
    common = config.groups["common"].sources[0]
    assert isinstance(common, GitSource)
    assert common.subdir == "skills/common"
    tools = config.groups["tools"].sources[0]
    assert isinstance(tools, LocalSource)
    assert tools.optional is True


def test_skillset_defaults_from_the_file_stem(tmp_path: Path) -> None:
    path = write(tmp_path / "etsi.toml", "[groups.g]\nsources = ['owner/repo']\n[skillset]\n")
    skillset = load_config([path]).skillset
    assert skillset.name == "etsi"
    assert skillset.title == "etsi"
    assert skillset.description == ""
    assert skillset.groups is None


def test_skillset_name_overrides_the_stem(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "[groups.g]\nsources = ['owner/repo']\n[skillset]\nname = 'chosen'\n")
    assert load_config([path]).skillset.name == "chosen"


def test_duplicate_group(tmp_path: Path) -> None:
    first = write(tmp_path / "a.toml", VALID)
    second = write(tmp_path / "b.toml", "[groups.common]\nsources = ['owner/repo']\n[skillset]\nname = 'x'\n")
    with pytest.raises(ConfigError, match="group 'common' is defined twice"):
        load_config([first, second])


def test_duplicate_skillset_first_wins(tmp_path: Path) -> None:
    first = write(tmp_path / "a.toml", "[groups.g]\nsources = ['owner/repo']\n[skillset]\nname = 'first'\n")
    second = write(tmp_path / "b.toml", "[skillset]\nname = 'second'\n")
    config = load_config([first, second])
    assert config.select().name == "first"
    assert [skillset.name for skillset in config.skillsets] == ["first"]
    assert [skillset.name for skillset in config.overridden] == ["second"]


def test_unknown_top_level_key(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "extra = 1\n")
    with pytest.raises(ConfigError, match="unknown key"):
        load_config([path])


def test_groups_not_a_table(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", 'groups = "x"\n')
    with pytest.raises(ConfigError, match=r"\[groups\] must be a table"):
        load_config([path])


def test_group_not_a_table(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "groups = { common = 1 }\n")
    with pytest.raises(ConfigError, match="groups.common must be a table"):
        load_config([path])


def test_skillset_not_a_table(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", 'skillset = "x"\n')
    with pytest.raises(ConfigError, match=r"\[skillset\] must be a table"):
        load_config([path])


def test_no_skillset(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "[groups.g]\nsources = ['owner/repo']\n")
    with pytest.raises(ConfigError, match=r"no \[skillset\] or \[skillsets\.<name>\] defined"):
        load_config([path])


def test_named_skillsets_merge_across_files(tmp_path: Path) -> None:
    first = write(
        tmp_path / "a.toml",
        "[groups.g]\nsources = ['owner/repo']\n[skillsets.etsi]\ntitle = 'ETSI'\n[skillsets.3gpp]\n",
    )
    second = write(tmp_path / "b.toml", "[skillsets.etsi]\ndescription = 'closest wins'\n")
    config = load_config([second, first])
    assert [skillset.name for skillset in config.skillsets] == ["3gpp", "etsi"]
    chosen = config.select("etsi")
    assert chosen.description == "closest wins"
    assert chosen.title == "etsi"
    assert [skillset.name for skillset in config.overridden] == ["etsi"]


def test_default_skillset_is_the_only_named_one(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "[groups.g]\nsources = ['owner/repo']\n[skillsets.solo]\n")
    assert load_config([path]).select().name == "solo"


def test_several_skillsets_need_a_name(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "[groups.g]\nsources = ['owner/repo']\n[skillsets.etsi]\n[skillsets.3gpp]\n")
    config = load_config([path])
    with pytest.raises(ConfigError, match=r"several skillsets declared \(3gpp, etsi\)"):
        config.select()
    with pytest.raises(ConfigError, match="unknown skillset 'nope'"):
        config.select("nope")


def test_singular_and_named_skillset_collide(tmp_path: Path) -> None:
    path = write(
        tmp_path / "a.toml",
        "[groups.g]\nsources = ['owner/repo']\n[skillset]\nname = 'same'\n[skillsets.same]\n",
    )
    with pytest.raises(ConfigError, match="skillset 'same' is declared twice"):
        load_config([path])


def test_named_skillset_unknown_key(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "[groups.g]\nsources = ['owner/repo']\n[skillsets.x]\nextra = 1\n")
    with pytest.raises(ConfigError, match=r"\[skillsets\.x\]"):
        load_config([path])


def test_named_skillset_selects_groups(tmp_path: Path) -> None:
    path = write(
        tmp_path / "a.toml",
        "[groups.a]\nsources = ['owner/repo']\n[groups.b]\nsources = ['owner/other']\n[skillsets.only]\ngroups = ['a']\n",
    )
    assert load_config([path]).select("only").groups == ("a",)


def test_unreadable_config(tmp_path: Path) -> None:
    directory = tmp_path / "dir"
    directory.mkdir()
    with pytest.raises(ConfigError, match="cannot read"):
        load_config([directory])


def test_invalid_toml(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "nope = [")
    with pytest.raises(ConfigError, match="a.toml"):
        load_config([path])


def test_group_needs_sources(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "[groups.g]\nsources = []\n[skillset]\nname = 'x'\n")
    with pytest.raises(ConfigError, match="'sources' must be a non-empty list"):
        load_config([path])


def test_group_sources_type(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "[groups.g]\nsources = \"x\"\n[skillset]\nname = 'x'\n")
    with pytest.raises(ConfigError, match="'sources' must be a non-empty list"):
        load_config([path])


def test_group_unknown_key(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "[groups.g]\nsources = [\"x\"]\notherkey = 1\n[skillset]\nname = 'x'\n")
    with pytest.raises(ConfigError, match="unknown key"):
        load_config([path])


def test_skillset_unknown_key(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "[groups.g]\nsources = ['owner/repo']\n[skillset]\nname = 'x'\nprofile = 'y'\n")
    with pytest.raises(ConfigError, match="unknown key"):
        load_config([path])


def test_skillset_title_empty(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "[groups.g]\nsources = ['owner/repo']\n[skillset]\nname = 'x'\ntitle = ' '\n")
    with pytest.raises(ConfigError, match="'title' must be a non-empty string"):
        load_config([path])


def test_skillset_description_empty(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "[groups.g]\nsources = ['owner/repo']\n[skillset]\nname = 'x'\ndescription = ''\n")
    with pytest.raises(ConfigError, match="'description' must be a non-empty string"):
        load_config([path])


def test_skillset_groups_empty(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "[groups.g]\nsources = ['owner/repo']\n[skillset]\nname = 'x'\ngroups = []\n")
    with pytest.raises(ConfigError, match="'groups' must be a non-empty list"):
        load_config([path])


def test_skillset_groups_item_type(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "[groups.g]\nsources = ['owner/repo']\n[skillset]\nname = 'x'\ngroups = [1]\n")
    with pytest.raises(ConfigError, match="must contain non-empty names"):
        load_config([path])


def test_skillset_unknown_group(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "[skillset]\nname = 'x'\ngroups = ['nope']\n")
    with pytest.raises(ConfigError, match="unknown group"):
        load_config([path])


def test_skillset_group_twice(tmp_path: Path) -> None:
    path = write(tmp_path / "a.toml", "[groups.g]\nsources = ['owner/repo']\n[skillset]\nname = 'x'\ngroups = ['g', 'g']\n")
    with pytest.raises(ConfigError, match="names group 'g' twice"):
        load_config([path])


def test_group_composes_other_groups(tmp_path: Path) -> None:
    text = "[groups.base]\nsources = ['owner/repo']\n[groups.top]\ngroups = ['base']\n[skillset]\nname = 'x'\ngroups = ['top']\n"
    config = load_config([write(tmp_path / "a.toml", text)])
    assert config.groups["top"].sources == ()
    assert config.groups["top"].groups == ("base",)


def test_group_unknown_reference(tmp_path: Path) -> None:
    text = "[groups.top]\ngroups = ['nope']\n[skillset]\nname = 'x'\n"
    with pytest.raises(ConfigError, match="names unknown group"):
        load_config([write(tmp_path / "a.toml", text)])


def test_group_reference_twice(tmp_path: Path) -> None:
    text = "[groups.g]\nsources = ['owner/repo']\n[groups.top]\ngroups = ['g', 'g']\n[skillset]\nname = 'x'\n"
    with pytest.raises(ConfigError, match="names group 'g' twice"):
        load_config([write(tmp_path / "a.toml", text)])


def test_group_cycle(tmp_path: Path) -> None:
    text = "[groups.a]\ngroups = ['b']\n[groups.b]\ngroups = ['a']\n[skillset]\nname = 'x'\n"
    with pytest.raises(ConfigError, match="groups form a cycle: a -> b -> a"):
        load_config([write(tmp_path / "a.toml", text)])


def test_group_needs_sources_or_groups(tmp_path: Path) -> None:
    text = "[groups.empty]\n[skillset]\nname = 'x'\n"
    with pytest.raises(ConfigError, match="needs 'sources', 'groups', or both"):
        load_config([write(tmp_path / "a.toml", text)])


def test_group_remembers_the_file_that_declared_it(tmp_path: Path) -> None:
    """Relative local sources resolve against the declaring file, not the working directory."""
    project = tmp_path / "project"
    nested = write(project / "nested" / "conf.toml", VALID)
    path = write(project / "skillsets.toml", "[groups.extra]\nsources = ['./shared']\n[skillset]\ngroups = ['extra']\n")
    config = load_config([nested, path])
    assert config.groups["common"].base == nested.parent
    assert config.groups["extra"].base == project


def test_a_referenced_group_keeps_its_own_base(tmp_path: Path) -> None:
    base = write(tmp_path / "shared" / "conf.toml", "[groups.base]\nsources = ['./lib']\n")
    top = write(tmp_path / "top.toml", "[groups.top]\ngroups = ['base']\n[skillset]\ngroups = ['top']\n")
    config = load_config([base, top])
    assert config.groups["base"].base == tmp_path / "shared"
    assert config.groups["top"].base == tmp_path


def test_basic_example() -> None:
    config = load_config([Path("examples/basic.toml")])
    assert config.skillset.name == "writing"
    assert config.skillset.groups == ("local", "writing")
    assert set(config.groups) == {"local", "shared", "writing"}
    assert config.groups["writing"].groups == ("shared",)


def test_composed_example() -> None:
    config = load_config([Path("examples/composed.toml")])
    assert [skillset.name for skillset in config.skillsets] == ["python", "typescript"]
    assert config.select("python").groups == ("python",)
    assert config.groups["python"].groups == ("core",)


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path
