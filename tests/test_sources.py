"""Tests for source parsing."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest

from skillsets_mcp.errors import ConfigError
from skillsets_mcp.sources import GitSource, LocalSource, parse_source


def test_github_shorthand() -> None:
    source = parse_source("owner/repo", where="conf")
    assert source == GitSource(locator="owner/repo", url="https://github.com/owner/repo.git")


def test_github_shorthand_with_dot_git() -> None:
    source = parse_source("owner/repo.git", where="conf")
    assert isinstance(source, GitSource)
    assert source.url == "https://github.com/owner/repo.git"


def test_github_shorthand_with_subdirs_and_ref() -> None:
    source = parse_source("owner/repo/skills/deeper@v1.2.0", where="conf")
    assert isinstance(source, GitSource)
    assert source.subdir == "skills/deeper"
    assert source.ref == "v1.2.0"
    assert source.locator == "owner/repo/skills/deeper@v1.2.0"


def test_github_shorthand_with_subdirs() -> None:
    source = parse_source("owner/repo/a/b", where="conf")
    assert isinstance(source, GitSource)
    assert source.subdir == "a/b"


def test_full_url() -> None:
    source = parse_source("https://github.com/owner/repo", where="conf")
    assert source == GitSource(locator="https://github.com/owner/repo", url="https://github.com/owner/repo")


def test_tree_url() -> None:
    source = parse_source("https://github.com/owner/repo/tree/main/skills/x", where="conf")
    assert isinstance(source, GitSource)
    assert source.url == "https://github.com/owner/repo"
    assert source.ref == "main"
    assert source.subdir == "skills/x"


def test_gitlab_tree_url() -> None:
    source = parse_source("https://forge.etsi.org/rep/a/b/-/tree/main/skills/c", where="conf")
    assert isinstance(source, GitSource)
    assert source.url == "https://forge.etsi.org/rep/a/b"
    assert source.ref == "main"
    assert source.subdir == "skills/c"


def test_tree_url_without_path_is_rejected() -> None:
    with pytest.raises(ConfigError, match="needs <branch>/<path>"):
        parse_source("https://github.com/owner/repo/tree/main", where="conf")


def test_tree_url_with_ref_is_rejected() -> None:
    with pytest.raises(ConfigError, match="names a ref twice"):
        parse_source("https://github.com/owner/repo/tree/main/x@v1", where="conf")


def test_ssh_url() -> None:
    source = parse_source("ssh://git@host/owner/repo.git", where="conf")
    assert source == GitSource(locator="ssh://git@host/owner/repo.git", url="ssh://git@host/owner/repo.git")


def test_scp_like_url() -> None:
    source = parse_source("git@host:owner/repo.git", where="conf")
    assert isinstance(source, GitSource)


def test_local_paths(tmp_path: Path) -> None:
    for locator in ("./skills", "../skills", "~/skills", "/abs/skills", "C:/skills"):
        source = parse_source(locator, where="conf")
        assert isinstance(source, LocalSource)
        assert source.path == Path(locator).expanduser()


def test_bare_name_is_local() -> None:
    assert isinstance(parse_source("skills", where="conf"), LocalSource)


def test_local_path_ref_key_is_refused() -> None:
    """A directory has no history to pin: reading the table and dropping the key would serve whatever it holds."""
    with pytest.raises(ConfigError, match=r"source '\./skills' is a local path and cannot pin a ref"):
        parse_source({"path": "./skills", "ref": "v1"}, where="conf")


def test_local_path_inline_ref_is_refused() -> None:
    """The string form is refused too, whichever way the path is spelled."""
    for locator in ("/abs/skills@v1", "~/skills@v1", "skills@v1"):
        with pytest.raises(ConfigError, match="is a local path and cannot pin a ref"):
            parse_source(locator, where="conf")


def test_table_form() -> None:
    source = parse_source({"path": "owner/repo/skills/x", "ref": "dev", "optional": True}, where="conf")
    assert isinstance(source, GitSource)
    assert source.locator == "owner/repo/skills/x@dev"
    assert source.ref == "dev"
    assert source.optional is True
    assert source.subdir == "skills/x"


def test_table_ref_becomes_part_of_the_name() -> None:
    """Every checkout needs a name of its own: the lock file and every message are keyed by it."""
    url = parse_source({"path": "https://gitlab.example/tools/skills", "ref": "v1"}, where="conf")
    ssh = parse_source({"path": "git@host:owner/repo.git", "ref": "v1"}, where="conf")
    assert isinstance(url, GitSource)
    assert url.locator == "https://gitlab.example/tools/skills@v1"
    assert isinstance(ssh, GitSource)
    assert ssh.locator == "git@host:owner/repo.git@v1"


def test_a_ref_the_locator_already_spells_is_not_repeated() -> None:
    inline = parse_source({"path": "owner/repo@v1"}, where="conf")
    tree = parse_source({"path": "https://github.com/owner/repo/tree/v1/skills"}, where="conf")
    assert isinstance(inline, GitSource)
    assert inline.locator == "owner/repo@v1"
    assert isinstance(tree, GitSource)
    assert tree.locator == "https://github.com/owner/repo/tree/v1/skills"


def test_table_unknown_key() -> None:
    with pytest.raises(ConfigError, match="unknown source key"):
        parse_source({"path": "owner/repo", "branch": "dev"}, where="conf")


def test_table_needs_path() -> None:
    with pytest.raises(ConfigError, match="string 'path'"):
        parse_source({"ref": "dev"}, where="conf")


def test_table_ref_type() -> None:
    with pytest.raises(ConfigError, match="non-string 'ref'"):
        parse_source({"path": "owner/repo", "ref": 3}, where="conf")


def test_table_optional_type() -> None:
    with pytest.raises(ConfigError, match="non-boolean 'optional'"):
        parse_source({"path": "owner/repo", "optional": "yes"}, where="conf")


def test_wrong_type() -> None:
    with pytest.raises(ConfigError, match="must be a string or a table"):
        parse_source(cast("str | dict[str, Any]", 3), where="conf")


def test_empty_source() -> None:
    with pytest.raises(ConfigError, match="empty source"):
        parse_source("   ", where="conf")


def test_ref_twice() -> None:
    with pytest.raises(ConfigError, match="names a ref twice"):
        parse_source({"path": "owner/repo@v1", "ref": "v2"}, where="conf")


def test_invalid_subdir() -> None:
    with pytest.raises(ConfigError, match="invalid subdirectory"):
        parse_source(r"owner/repo/../x".replace("..", "."), where="conf")
    with pytest.raises(ConfigError, match="invalid subdirectory"):
        parse_source("owner/repo/a//b", where="conf")


def test_backslash_subdir() -> None:
    source = parse_source(r"owner/repo/a\b", where="conf")
    assert isinstance(source, GitSource)
    assert source.subdir == "a/b"
