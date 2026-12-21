"""Tests for checking a declaration without resolving it."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from dulwich.repo import Repo

from skillsets_mcp.config import Config, Skillset, load_config
from skillsets_mcp.sources import LocalSource
from skillsets_mcp.validate import Report, repository_root, validate

WRITE = Callable[..., Path]


def test_a_clean_declaration_has_no_findings(project: Path, make_skill: WRITE, fake_home: Path) -> None:
    make_skill("repo/skills/one")
    make_skill("repo/skills/two")
    report = check(
        project,
        """
[skillsets.base]
sources = ["./skills"]
""",
        home=fake_home,
    )
    assert report.ok
    assert report.counts == {"base": 2}
    assert report.partial == frozenset()


def test_a_source_outside_the_repository_is_refused(project: Path, make_skill: WRITE, fake_home: Path) -> None:
    make_skill("outside/one")
    report = check(
        project,
        """
[skillsets.base]
sources = ["../outside"]
""",
        home=fake_home,
    )
    assert not report.ok
    assert "is outside" in report.findings[0].message


def test_a_source_that_does_not_exist_is_refused(project: Path, fake_home: Path) -> None:
    report = check(
        project,
        """
[skillsets.base]
sources = ["./nowhere"]
""",
        home=fake_home,
    )
    assert not report.ok
    assert "does not exist" in report.findings[0].message


def test_an_optional_source_that_does_not_exist_is_only_noted(project: Path, fake_home: Path) -> None:
    report = check(
        project,
        """
[skillsets.base]
sources = [{ path = "./nowhere", optional = true }]
""",
        home=fake_home,
    )
    assert report.ok
    assert report.reports["base"][0].skipped == f"does not exist: {project / 'nowhere'}"


def test_a_git_source_is_not_checked(project: Path, fake_home: Path) -> None:
    report = check(
        project,
        """
[skillsets.base]
sources = ["gh:acme/lib/skills"]
""",
        home=fake_home,
    )
    assert report.ok
    assert report.partial == frozenset({"base"})
    skipped = report.reports["base"][0].skipped
    assert skipped is not None
    assert "not checked without a cache" in skipped


def test_a_skill_name_provided_twice_is_refused(project: Path, make_skill: WRITE, fake_home: Path) -> None:
    make_skill("repo/skills/one")
    report = check(
        project,
        """
[skillsets.base]
sources = ["./skills"]

[skillsets.other]
sources = ["./skills"]

[skillsets.all]
include = ["base", "other"]
""",
        home=fake_home,
    )
    assert not report.ok
    assert "provided twice" in report.findings[0].message


def test_two_sources_with_the_same_skill_name_are_refused(project: Path, make_skill: WRITE, fake_home: Path) -> None:
    make_skill("repo/a/one")
    make_skill("repo/b/one")
    report = check(
        project,
        """
[skillsets.base]
sources = ["./a", "./b"]
""",
        home=fake_home,
    )
    assert not report.ok
    assert "is provided by both" in report.findings[0].message


def test_a_skillset_without_skills_is_refused(project: Path, fake_home: Path) -> None:
    (project / "empty").mkdir()
    report = check(
        project,
        """
[skillsets.base]
sources = ["./empty"]
""",
        home=fake_home,
    )
    assert not report.ok
    assert "resolved to 0 skills" in report.findings[0].message


def test_an_invalid_skill_is_refused(project: Path, fake_home: Path) -> None:
    folder = project / "bad"
    folder.mkdir()
    (folder / "SKILL.md").write_text("---\nname: other\ndescription: D.\n---\n", encoding="utf-8", newline="\n")
    report = check(
        project,
        """
[skillsets.base]
sources = ["./bad"]
""",
        home=fake_home,
    )
    assert not report.ok
    assert "must match" in report.findings[0].message


def test_the_user_layer_may_point_outside_the_repository(tmp_path: Path, make_skill: WRITE, fake_home: Path) -> None:
    """One machine's own configuration is not published, so it may reach further."""
    make_skill("home/skills/one")
    layer = fake_home / ".config" / "skillsets"
    layer.mkdir(parents=True)
    loaded = load_config(
        [
            write_config(
                layer,
                """
[skillsets.base]
sources = ["../../skills"]
""",
            )
        ]
    )
    report = validate(loaded, ["base"], root=tmp_path / "repo", home=fake_home)
    assert report.ok


def test_a_declaration_in_a_repository_may_not_leave_it(tmp_path: Path, make_skill: WRITE, fake_home: Path) -> None:
    """The repository that publishes a declaration is the boundary its sources may not cross."""
    root = tmp_path / "repo"
    (root / "config").mkdir(parents=True)
    repo = Repo.init(str(root))
    repo.close()
    make_skill("repo/skills/one")
    make_skill("outside/two")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    loaded = load_config(
        [
            write_config(
                root / "config",
                """
[skillsets.base]
sources = ["../skills"]
""",
            )
        ]
    )
    report = validate(loaded, ["base"], root=elsewhere, home=fake_home)
    assert report.ok
    assert report.counts == {"base": 1}

    escaping = load_config(
        [
            write_config(
                root / "config",
                """
[skillsets.base]
sources = ["../../outside"]
""",
            )
        ]
    )
    report = validate(escaping, ["base"], root=elsewhere, home=fake_home)
    assert not report.ok
    assert "is outside" in report.findings[0].message


def test_a_declaration_without_a_file_is_checked_against_the_repository(tmp_path: Path, make_skill: WRITE, fake_home: Path) -> None:
    """A declaration that names no file belongs to the repository it is read in."""
    make_skill("repo/skills/one")
    config = Config(
        skillsets={"base": Skillset(name="base", sources=(LocalSource(locator="./skills", path=tmp_path / "repo" / "skills"),), base=tmp_path / "repo")},
        files=(),
    )
    report = validate(config, ["base"], root=tmp_path / "repo", home=fake_home)
    assert report.ok
    assert report.counts == {"base": 1}


def test_a_machine_without_a_user_layer_checks_against_the_home_directory(
    tmp_path: Path, make_skill: WRITE, fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hierarchy that offers no user layer leaves the home directory as the boundary."""

    class WithoutUserLayer:
        @staticmethod
        def writable_location(scope: str, *, cwd: Path, home: Path) -> Path | None:
            return None

    monkeypatch.setattr("skillsets_mcp.validate.HIERARCHY", WithoutUserLayer)
    make_skill("home/skills/one")
    loaded = load_config(
        [
            write_config(
                fake_home,
                """
[skillsets.base]
sources = ["./skills"]
""",
            )
        ]
    )
    report = validate(loaded, ["base"], root=tmp_path / "repo", home=fake_home)
    assert report.ok


def test_a_skillset_kind_source_is_not_checked_by_validate(project: Path, fake_home: Path) -> None:
    report = check(
        project,
        '[skillsets.base]\nsources = [{ path = "./nested", kind = "skillsets" }]\n',
        home=fake_home,
    )
    assert report.ok
    assert report.reports["base"][0].skipped == "not checked by validate"


def check(root: Path, text: str, *, home: Path) -> Report:
    """Check the declaration of ``root``, the way the command does."""
    loaded = load_config([write_config(root, text)])
    return validate(loaded, sorted(loaded.skillsets), root=root, home=home)


def test_only_the_named_closure_is_checked(project: Path, make_skill: WRITE, fake_home: Path) -> None:
    make_skill("repo/skills/one")
    loaded = load_config(
        [
            write_config(
                project,
                """
[skillsets.base]
sources = ["./skills"]

[skillsets.other]
sources = ["./skills"]
""",
            )
        ]
    )
    report = validate(loaded, ["base"], root=project, home=fake_home)
    assert set(report.reports) == {"base"}
    assert set(report.counts) == {"base"}


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A project directory; its declaration lives inside it."""
    root = tmp_path / "repo"
    root.mkdir()
    return root


def write_config(directory: Path, text: str, name: str = "skillsets.toml") -> Path:
    path = directory / name
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def test_repository_root_finds_the_repository(tmp_path: Path) -> None:
    """The fixture needs a real repository; dulwich is the only git library here."""
    root = tmp_path / "repo"
    root.mkdir()
    repo = Repo.init(str(root))
    repo.close()
    (root / "sub").mkdir()
    assert repository_root(root / "sub") == root.resolve()


def test_repository_root_without_a_repository_is_the_path_itself(tmp_path: Path) -> None:
    assert repository_root(tmp_path) == tmp_path


def test_a_bare_repository_has_no_working_tree(tmp_path: Path) -> None:
    """A bare repository holds no files, so no path can stay inside it."""
    root = tmp_path / "bare.git"
    root.mkdir()
    repo = Repo.init_bare(str(root))
    repo.close()
    assert repository_root(root) == root
