"""Tests for source parsing."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest

from skillsets_mcp.errors import ConfigError
from skillsets_mcp.sources import Backend, GitSource, LocalSource, is_selected, parse_source, validate_backend


def test_github_backend() -> None:
    source = parse_source("gh:owner/repo", where="conf")
    assert source == GitSource(
        locator="gh:owner/repo",
        url="https://github.com/owner/repo.git",
        backend="gh",
        repo_path="owner/repo",
    )


def test_codeberg_backend() -> None:
    source = parse_source("cb:owner/repo", where="conf")
    assert isinstance(source, GitSource)
    assert source.url == "https://codeberg.org/owner/repo.git"


def test_gitlab_backend_allows_nested_groups() -> None:
    source = parse_source("gl:group/sub/repo//other/path", where="conf")
    assert isinstance(source, GitSource)
    assert source.url == "https://gitlab.com/group/sub/repo.git"
    assert source.repo_path == "group/sub/repo"
    assert source.subdir == "other/path"
    assert source.from_root is True


def test_github_backend_with_subdir_and_ref() -> None:
    source = parse_source("gh:owner/repo/deeper@v1.2.0", where="conf")
    assert isinstance(source, GitSource)
    assert source.subdir == "deeper"
    assert source.ref == "v1.2.0"
    assert source.locator == "gh:owner/repo/deeper@v1.2.0"


def test_github_backend_conventional_skills_prefix_is_stripped() -> None:
    source = parse_source("gh:owner/repo/skills/deeper", where="conf")
    assert isinstance(source, GitSource)
    assert source.subdir == "deeper"
    assert source.from_root is False


def test_github_backend_double_slash_forces_repository_root() -> None:
    source = parse_source("gh:owner/repo//skills/deeper", where="conf")
    assert isinstance(source, GitSource)
    assert source.subdir == "skills/deeper"
    assert source.from_root is True


def test_skillset_kind_uses_skillsets_conventional_root() -> None:
    source = parse_source("gh:owner/repo/3gpp", where="conf", default_kind="skillsets")
    assert isinstance(source, GitSource)
    assert source.kind == "skillsets"
    assert source.subdir == "3gpp"
    explicit = parse_source("gh:owner/repo/skillsets/3gpp", where="conf", default_kind="skillsets")
    assert isinstance(explicit, GitSource)
    assert explicit.subdir == "3gpp"


def test_backend_needs_repository_path() -> None:
    with pytest.raises(ConfigError, match="needs a repository path after gh:"):
        parse_source("gh:owner", where="conf")


def test_unknown_backend() -> None:
    with pytest.raises(ConfigError, match="unknown backend 'nope' — known: cb, gh, gl"):
        parse_source("nope:owner/repo", where="conf")


def test_custom_backend() -> None:
    backends = {"local": Backend("local", "https://git.example/{repo}.git", 2)}
    source = parse_source("local:team/repo/sub", where="conf", backends=backends)
    assert isinstance(source, GitSource)
    assert source.url == "https://git.example/team/repo.git"
    assert source.subdir == "sub"


def test_backend_invalid_repository_path() -> None:
    with pytest.raises(ConfigError, match="invalid repository path"):
        parse_source("gh:owner/../repo", where="conf")


def test_validate_backend() -> None:
    assert validate_backend("mine", {"url": "https://git.example/{repo}.git"}, "conf") == Backend(
        "mine",
        "https://git.example/{repo}.git",
    )
    assert validate_backend("mine", {"url": "https://git.example/{repo}.git", "repo_segments": 2}, "conf").repo_segments == 2


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({}, "'url' must be a non-empty string"),
        ({"url": ""}, "'url' must be a non-empty string"),
        ({"url": "https://git.example/repo"}, "must contain \\{repo\\}"),
        ({"url": "https://git.example/{repo}", "repo_segments": 0}, "positive integer"),
        ({"url": "https://git.example/{repo}", "repo_segments": True}, "positive integer"),
        ({"url": "https://git.example/{repo}", "colour": "x"}, "unknown key"),
    ],
)
def test_validate_backend_refusals(body: dict[str, Any], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        validate_backend("mine", body, "conf")


def test_validate_backend_name() -> None:
    with pytest.raises(ConfigError, match="backend name"):
        validate_backend("Bad", {"url": "https://git.example/{repo}"}, "conf")


def test_full_url() -> None:
    source = parse_source("https://github.com/owner/repo", where="conf")
    assert source == GitSource(locator="https://github.com/owner/repo", url="https://github.com/owner/repo")


def test_tree_url() -> None:
    source = parse_source("https://github.com/owner/repo/tree/main/skills/x", where="conf")
    assert isinstance(source, GitSource)
    assert source.url == "https://github.com/owner/repo"
    assert source.ref == "main"
    assert source.subdir == "skills/x"
    assert source.from_root is True


def test_gitlab_tree_url() -> None:
    source = parse_source("https://forge.etsi.org/rep/a/b/-/tree/main/skills/c", where="conf")
    assert isinstance(source, GitSource)
    assert source.url == "https://forge.etsi.org/rep/a/b"
    assert source.ref == "main"
    assert source.subdir == "skills/c"
    assert source.from_root is True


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
    source = parse_source({"path": "gh:owner/repo/skills/x", "ref": "dev", "optional": True}, where="conf")
    assert isinstance(source, GitSource)
    assert source.locator == "gh:owner/repo/skills/x@dev"
    assert source.ref == "dev"
    assert source.optional is True
    assert source.subdir == "x"


def test_table_select_exclude_and_kind() -> None:
    source = parse_source(
        {"path": "gh:owner/repo", "kind": "skillsets", "select": "3gpp", "exclude": ["re:^old-", "tmp-*"]},
        where="conf",
    )
    assert isinstance(source, GitSource)
    assert source.kind == "skillsets"
    assert source.select == ("3gpp",)
    assert source.exclude == ("re:^old-", "tmp-*")
    assert is_selected("3gpp", source.select, source.exclude)
    assert not is_selected("old-x", source.select, source.exclude)


def test_invalid_kind() -> None:
    with pytest.raises(ConfigError, match="invalid 'kind'"):
        parse_source({"path": "gh:owner/repo", "kind": "other"}, where="conf")


@pytest.mark.parametrize("value", [3, [], [""], ["ok", 3]])
def test_invalid_patterns(value: object) -> None:
    with pytest.raises(ConfigError, match="invalid 'select'"):
        parse_source({"path": "gh:owner/repo", "select": value}, where="conf")


def test_invalid_regex_pattern() -> None:
    with pytest.raises(ConfigError, match="invalid regex"):
        parse_source({"path": "gh:owner/repo", "exclude": "re:("}, where="conf")


def test_table_ref_becomes_part_of_the_name() -> None:
    """Every checkout needs a name of its own: the lock file and every message are keyed by it."""
    url = parse_source({"path": "https://gitlab.example/tools/skills", "ref": "v1"}, where="conf")
    ssh = parse_source({"path": "git@host:owner/repo.git", "ref": "v1"}, where="conf")
    assert isinstance(url, GitSource)
    assert url.locator == "https://gitlab.example/tools/skills@v1"
    assert isinstance(ssh, GitSource)
    assert ssh.locator == "git@host:owner/repo.git@v1"


def test_a_ref_the_locator_already_spells_is_not_repeated() -> None:
    inline = parse_source({"path": "gh:owner/repo@v1"}, where="conf")
    tree = parse_source({"path": "https://github.com/owner/repo/tree/v1/skills"}, where="conf")
    assert isinstance(inline, GitSource)
    assert inline.locator == "gh:owner/repo@v1"
    assert isinstance(tree, GitSource)
    assert tree.locator == "https://github.com/owner/repo/tree/v1/skills"


def test_table_unknown_key() -> None:
    with pytest.raises(ConfigError, match="unknown source key"):
        parse_source({"path": "gh:owner/repo", "branch": "dev"}, where="conf")


def test_table_needs_path() -> None:
    with pytest.raises(ConfigError, match="string 'path'"):
        parse_source({"ref": "dev"}, where="conf")


def test_table_ref_type() -> None:
    with pytest.raises(ConfigError, match="non-string 'ref'"):
        parse_source({"path": "gh:owner/repo", "ref": 3}, where="conf")


def test_table_optional_type() -> None:
    with pytest.raises(ConfigError, match="non-boolean 'optional'"):
        parse_source({"path": "gh:owner/repo", "optional": "yes"}, where="conf")


def test_wrong_type() -> None:
    with pytest.raises(ConfigError, match="must be a string or a table"):
        parse_source(cast("str | dict[str, Any]", 3), where="conf")


def test_empty_source() -> None:
    with pytest.raises(ConfigError, match="empty source"):
        parse_source("   ", where="conf")


def test_ref_twice() -> None:
    with pytest.raises(ConfigError, match="names a ref twice"):
        parse_source({"path": "gh:owner/repo@v1", "ref": "v2"}, where="conf")


def test_invalid_subdir() -> None:
    with pytest.raises(ConfigError, match="invalid subdirectory"):
        parse_source("gh:owner/repo/./x", where="conf")
    with pytest.raises(ConfigError, match="invalid subdirectory"):
        parse_source("gh:owner/repo/a//b", where="conf")


def test_backslash_subdir() -> None:
    source = parse_source(r"gh:owner/repo/a\b", where="conf")
    assert isinstance(source, GitSource)
    assert source.subdir == "a/b"
