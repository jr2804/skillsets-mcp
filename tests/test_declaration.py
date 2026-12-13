"""Tests for where a project declares its skillsets."""

from __future__ import annotations

from pathlib import Path

import pytest

from skillsets_mcp import declaration
from skillsets_mcp.errors import ConfigError

VALID = """
[skillsets.common]
sources = ["owner/repo/skills/common"]
"""


def test_is_local_knows_the_three_spellings() -> None:
    assert declaration.is_local(Path(".skillsets.toml"))
    assert declaration.is_local(Path("skillsets.local.toml"))
    assert declaration.is_local(Path(".skillsets.local.toml"))
    assert not declaration.is_local(Path("skillsets.toml"))


def test_advertised_files_absent(tmp_path: Path) -> None:
    assert declaration.advertised_files(tmp_path) is None


def test_advertised_files_without_a_table(tmp_path: Path) -> None:
    write(tmp_path / "pyproject.toml", "[project]\nname = 'x'\n")
    assert declaration.advertised_files(tmp_path) is None


def test_advertised_files_without_configs(tmp_path: Path) -> None:
    write(tmp_path / "pyproject.toml", "[tool.skillsets]\nother = 1\n")
    assert declaration.advertised_files(tmp_path) is None


def test_advertised_files_with_a_table_that_is_not_a_table(tmp_path: Path) -> None:
    write(tmp_path / "pyproject.toml", "[tool]\nskillsets = 'nope'\n")
    assert declaration.advertised_files(tmp_path) is None


def test_advertised_files_names_the_files(tmp_path: Path) -> None:
    first = write(tmp_path / "a.toml")
    second = write(tmp_path / "b.toml")
    write(tmp_path / "pyproject.toml", "[tool.skillsets]\nconfigs = ['a.toml', 'b.toml']\n")
    assert declaration.advertised_files(tmp_path) == (first, second)


def test_advertised_files_rejects_a_broken_file(tmp_path: Path) -> None:
    write(tmp_path / "pyproject.toml", "[tool.skillsets\n")
    with pytest.raises(ConfigError, match="pyproject.toml"):
        declaration.advertised_files(tmp_path)


def test_advertised_files_rejects_a_value_that_is_not_a_list_of_paths(tmp_path: Path) -> None:
    write(tmp_path / "pyproject.toml", "[tool.skillsets]\nconfigs = 'a.toml'\n")
    with pytest.raises(ConfigError, match="needs a list of paths"):
        declaration.advertised_files(tmp_path)


def test_advertised_files_rejects_a_missing_file(tmp_path: Path) -> None:
    write(tmp_path / "pyproject.toml", "[tool.skillsets]\nconfigs = ['absent.toml']\n")
    with pytest.raises(ConfigError, match="names missing file"):
        declaration.advertised_files(tmp_path)


def test_advertised_files_rejects_a_machine_local_file(tmp_path: Path) -> None:
    write(tmp_path / "a.local.toml")
    write(tmp_path / "pyproject.toml", "[tool.skillsets]\nconfigs = ['a.local.toml']\n")
    with pytest.raises(ConfigError, match="machine-local"):
        declaration.advertised_files(tmp_path)


def test_advertised_files_rejects_a_path_outside_the_repository(tmp_path: Path) -> None:
    write(tmp_path.parent / "outside.toml")
    write(tmp_path / "pyproject.toml", "[tool.skillsets]\nconfigs = ['../outside.toml']\n")
    with pytest.raises(ConfigError, match="outside the repository"):
        declaration.advertised_files(tmp_path)


def test_directory_files_absent(tmp_path: Path) -> None:
    assert declaration.directory_files(tmp_path, include_local=True) == ()


def test_directory_files_reads_the_local_variant_first(tmp_path: Path) -> None:
    shared = write(tmp_path / "skillsets" / "20-writer.toml")
    local = write(tmp_path / "skillsets" / "20-writer.local.toml")
    assert declaration.directory_files(tmp_path, include_local=True) == (local, shared)


def test_directory_files_skips_the_machine_local_variants(tmp_path: Path) -> None:
    shared = write(tmp_path / "skillsets" / "20-writer.toml")
    write(tmp_path / "skillsets" / "20-writer.local.toml")
    write(tmp_path / "skillsets" / ".hidden.toml")
    assert declaration.directory_files(tmp_path, include_local=False) == (shared,)


def test_project_files_reads_the_directory_before_the_single_file(tmp_path: Path) -> None:
    directory = write(tmp_path / "skillsets" / "base.toml")
    single = write(tmp_path / "skillsets.toml")
    assert declaration.project_files(tmp_path, include_local=True) == (directory, single)


def test_project_files_follows_the_hierarchy_order(tmp_path: Path) -> None:
    dot_local = write(tmp_path / ".skillsets.local.toml")
    local = write(tmp_path / "skillsets.local.toml")
    dot = write(tmp_path / ".skillsets.toml")
    shared = write(tmp_path / "skillsets.toml")
    config_file = write(tmp_path / ".config" / "skillsets.toml")
    main = write(tmp_path / ".config" / "skillsets" / "config.toml")
    dropin = write(tmp_path / ".config" / "skillsets" / "conf.d" / "a.toml")
    assert declaration.project_files(tmp_path, include_local=True) == (
        dot_local,
        local,
        dot,
        shared,
        config_file,
        main,
        dropin,
    )


def test_project_files_skips_the_machine_local_variants(tmp_path: Path) -> None:
    write(tmp_path / ".skillsets.local.toml")
    write(tmp_path / ".skillsets.toml")
    shared = write(tmp_path / "skillsets.toml")
    assert declaration.project_files(tmp_path, include_local=False) == (shared,)


def test_project_files_follows_the_advertised_files(tmp_path: Path) -> None:
    write(tmp_path / "skillsets.toml")
    advertised = write(tmp_path / "config" / "mine.toml")
    write(tmp_path / "pyproject.toml", "[tool.skillsets]\nconfigs = ['config/mine.toml']\n")
    assert declaration.project_files(tmp_path, include_local=True) == (advertised,)


def test_scope_files_adds_the_user_layer(tmp_path: Path) -> None:
    project = write(tmp_path / "project" / "skillsets.toml")
    user = write(tmp_path / "home" / ".config" / "skillsets" / "config.toml")
    assert declaration.scope_files(tmp_path / "project", tmp_path / "home") == [project, user]


def test_scope_files_reads_a_file_once(tmp_path: Path) -> None:
    shared = write(tmp_path / "skillsets.toml")
    assert declaration.scope_files(tmp_path, tmp_path) == [shared]


def write(path: Path, text: str = VALID) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path
