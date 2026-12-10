"""Tests for resolving sources into skills."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from skillsets_mcp.cache import source_dir
from skillsets_mcp.catalog import (
    SourceReport,
    discover_skills,
    expand_skillsets,
    merge_reports,
    resolve_skillset,
    resolve_sources,
    source_root,
)
from skillsets_mcp.config import Config, Skillset
from skillsets_mcp.errors import CatalogError
from skillsets_mcp.sources import GitSource, LocalSource

WRITE = Callable[..., Path]


def test_discover_a_single_skill_root(make_skill: WRITE) -> None:
    root = make_skill("solo")
    assert [skill.name for skill in discover_skills(root)] == ["solo"]


def test_discover_a_container(tmp_path: Path, make_skill: WRITE) -> None:
    make_skill("root/a")
    make_skill("root/z/deep")
    assert [skill.name for skill in discover_skills(tmp_path / "root")] == ["a", "deep"]


def test_discover_stops_at_three_levels(tmp_path: Path, make_skill: WRITE) -> None:
    make_skill("root/a/b/c/d")
    assert discover_skills(tmp_path / "root") == []


def test_discover_skips_dot_directories(tmp_path: Path, make_skill: WRITE) -> None:
    make_skill("root/.hidden/x")
    assert discover_skills(tmp_path / "root") == []


def test_discover_shadowing_stops_at_the_first_skill(tmp_path: Path, make_skill: WRITE) -> None:
    make_skill("root/a")
    make_skill("root/a/b")
    assert [skill.name for skill in discover_skills(tmp_path / "root")] == ["a"]


def test_discover_rejects_an_invalid_skill(tmp_path: Path) -> None:
    folder = tmp_path / "bad"
    folder.mkdir()
    (folder / "SKILL.md").write_text("---\nname: other\ndescription: D.\n---\n", encoding="utf-8", newline="\n")
    with pytest.raises(CatalogError, match="bad"):
        discover_skills(tmp_path)


def test_source_root_local(make_skill: WRITE) -> None:
    root = make_skill("solo")
    assert source_root(local(root), Path("cache")) == (root, None)


def test_source_root_local_missing(tmp_path: Path) -> None:
    missing = tmp_path / "absent"
    with pytest.raises(CatalogError, match="does not exist"):
        source_root(local(missing), tmp_path)
    assert source_root(local(missing, optional=True), tmp_path) == (None, f"does not exist: {missing}")


def test_source_root_resolves_a_relative_path_against_the_declaring_file(tmp_path: Path, make_skill: WRITE) -> None:
    root = make_skill("project/skills")
    declared = tmp_path / "project" / "nested" / "conf.toml"
    declared.parent.mkdir(parents=True)
    relative = LocalSource(locator="../skills", path=Path("../skills"))
    found, reason = source_root(relative, tmp_path / "cache", base=declared.parent)
    assert reason is None
    assert found is not None
    assert found.resolve() == root


def test_source_root_keeps_an_absolute_path_under_a_base(tmp_path: Path, make_skill: WRITE) -> None:
    root = make_skill("elsewhere")
    assert source_root(local(root), tmp_path / "cache", base=tmp_path / "project") == (root, None)


def test_source_root_without_a_base_stays_cwd_relative(tmp_path: Path, make_skill: WRITE, monkeypatch: pytest.MonkeyPatch) -> None:
    make_skill("here/skills")
    monkeypatch.chdir(tmp_path / "here")
    relative = LocalSource(locator="skills", path=Path("skills"))
    found, reason = source_root(relative, tmp_path / "cache")
    assert reason is None
    assert found is not None
    assert found.resolve() == tmp_path / "here" / "skills"


def test_source_root_reports_the_resolved_path_when_missing(tmp_path: Path) -> None:
    base = tmp_path / "project"
    relative = LocalSource(locator="skills", path=Path("skills"), optional=True)
    assert source_root(relative, tmp_path / "cache", base=base) == (None, f"does not exist: {base / 'skills'}")


def test_source_root_git_not_synced(tmp_path: Path) -> None:
    with pytest.raises(CatalogError, match="is not synced — run skillsets-mcp sync"):
        source_root(git(), tmp_path)
    assert source_root(git(optional=True), tmp_path) == (None, "is not synced — run skillsets-mcp sync")


def test_source_root_git_synced(tmp_path: Path) -> None:
    source = git()
    target = source_dir(tmp_path, source)
    (target / ".git").mkdir(parents=True)
    assert source_root(source, tmp_path) == (target, None)


def test_source_root_git_subdir(tmp_path: Path) -> None:
    source = git(subdir="skills/x")
    target = source_dir(tmp_path, source)
    (target / ".git").mkdir(parents=True)
    with pytest.raises(CatalogError, match="has no directory 'skills/x'"):
        source_root(source, tmp_path)
    assert source_root(git(subdir="skills/x", optional=True), tmp_path) == (None, "has no directory 'skills/x' in the checkout")
    (target / "skills" / "x").mkdir(parents=True)
    assert source_root(source, tmp_path) == (target / "skills" / "x", None)


def test_resolve_sources_skips_an_optional_failure(tmp_path: Path) -> None:
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "SKILL.md").write_text("---\nname: other\ndescription: D.\n---\n", encoding="utf-8", newline="\n")
    skillset = Skillset(name="g", sources=(local(broken, optional=True), local(tmp_path / "absent", optional=True)))
    reports = resolve_sources(skillset, tmp_path)
    assert [report.skipped is not None for report in reports] == [True, True]
    assert reports[0].root == broken
    strict = Skillset(name="g", sources=(local(broken),))
    with pytest.raises(CatalogError, match="broken"):
        resolve_sources(strict, tmp_path)


def test_merge_reports_keeps_the_declaration_order(make_skill: WRITE) -> None:
    root = make_skill("root/a")
    report = SourceReport(skillset="g", source=local(root.parent), root=root.parent, skills=tuple(discover_skills(root.parent)))
    assert list(merge_reports([report])) == ["a"]


def test_merge_reports_rejects_a_duplicate_across_sources(make_skill: WRITE) -> None:
    first = make_skill("one/same")
    second = make_skill("two/same")
    reports = [
        SourceReport(skillset="g", source=local(first.parent, locator="first"), root=first.parent, skills=tuple(discover_skills(first.parent))),
        SourceReport(skillset="g", source=local(second.parent, locator="second"), root=second.parent, skills=tuple(discover_skills(second.parent))),
    ]
    with pytest.raises(CatalogError, match="skill 'same' is provided by both first and second"):
        merge_reports(reports)


def test_merge_reports_rejects_a_duplicate_inside_one_source(tmp_path: Path, make_skill: WRITE) -> None:
    make_skill("root/a/dupe")
    make_skill("root/b/dupe")
    report = SourceReport(skillset="g", source=local(tmp_path / "root"), root=tmp_path / "root", skills=tuple(discover_skills(tmp_path / "root")))
    with pytest.raises(CatalogError, match="skill 'dupe' is provided twice by"):
        merge_reports([report])


def test_expand_skillsets_puts_includes_first() -> None:
    pool = {
        "top": Skillset(name="top", sources=(), include=("mid",)),
        "mid": Skillset(name="mid", sources=(), include=("leaf",)),
        "leaf": Skillset(name="leaf", sources=()),
    }
    assert [item.name for item in expand_skillsets(pool, ["top"])] == ["leaf", "mid", "top"]


def test_expand_skillsets_lists_a_shared_dependency_once() -> None:
    pool = {
        "top": Skillset(name="top", sources=(), include=("a", "b")),
        "a": Skillset(name="a", sources=(), include=("leaf",)),
        "b": Skillset(name="b", sources=(), include=("leaf",)),
        "leaf": Skillset(name="leaf", sources=()),
    }
    assert [item.name for item in expand_skillsets(pool, ["top"])] == ["leaf", "a", "b", "top"]


def test_resolve_skillset_expands_includes(make_skill: WRITE) -> None:
    first = make_skill("one/a")
    second = make_skill("two/b")
    loaded = config(
        [
            Skillset(name="leaf", sources=(local(first.parent),)),
            Skillset(name="top", sources=(local(second.parent),), include=("leaf",)),
        ]
    )
    resolution = resolve_skillset(loaded, make_cache(make_skill), "top")
    assert [report.skillset for report in resolution.sources] == ["leaf", "top"]
    assert [skill.name for skill in resolution.skills] == ["a", "b"]


def test_resolve_skillset_resolves_a_diamond_once(make_skill: WRITE) -> None:
    shared = make_skill("shared/c")
    first = make_skill("one/a")
    second = make_skill("two/b")
    loaded = config(
        [
            Skillset(name="leaf", sources=(local(shared.parent),)),
            Skillset(name="a", sources=(local(first.parent),), include=("leaf",)),
            Skillset(name="b", sources=(local(second.parent),), include=("leaf",)),
            Skillset(name="top", sources=(), include=("a", "b")),
        ]
    )
    resolution = resolve_skillset(loaded, make_cache(make_skill), "top")
    assert [skill.name for skill in resolution.skills] == ["c", "a", "b"]


def test_resolve_skillset_selects_includes_in_order(make_skill: WRITE) -> None:
    first = make_skill("one/a")
    second = make_skill("two/b")
    loaded = config(
        [
            Skillset(name="one", sources=(local(first.parent),)),
            Skillset(name="two", sources=(local(second.parent),)),
            Skillset(name="top", sources=(), include=("two", "one")),
        ]
    )
    assert [skill.name for skill in resolve_skillset(loaded, make_cache(make_skill), "top").skills] == ["b", "a"]


def test_resolve_skillset_serves_an_included_skillset_on_its_own(make_skill: WRITE) -> None:
    leaf = make_skill("root/a")
    loaded = config(
        [
            Skillset(name="leaf", sources=(local(leaf.parent),)),
            Skillset(name="top", sources=(), include=("leaf",)),
        ]
    )
    assert [skill.name for skill in resolve_skillset(loaded, make_cache(make_skill), "leaf").skills] == ["a"]


def test_resolve_skillset_rejects_a_duplicate_between_skillsets(make_skill: WRITE) -> None:
    first = make_skill("one/same")
    second = make_skill("two/same")
    loaded = config(
        [
            Skillset(name="one", sources=(local(first.parent, locator="first"),)),
            Skillset(name="two", sources=(local(second.parent, locator="second"),)),
            Skillset(name="top", sources=(), include=("one", "two")),
        ]
    )
    with pytest.raises(CatalogError, match="provided by both first and second"):
        resolve_skillset(loaded, make_cache(make_skill), "top")


def test_resolve_skillset_rejects_an_empty_local_set(tmp_path: Path, make_skill: WRITE) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    loaded = config([Skillset(name="g", sources=(local(empty),))])
    with pytest.raises(CatalogError, match="resolved to 0 skills$"):
        resolve_skillset(loaded, make_cache(make_skill), "g")


def test_resolve_skillset_hints_at_sync_for_an_empty_git_set(make_skill: WRITE) -> None:
    loaded = config([Skillset(name="g", sources=(git(optional=True),))])
    with pytest.raises(CatalogError, match="run skillsets-mcp sync"):
        resolve_skillset(loaded, make_cache(make_skill), "g")


def git(*, subdir: str | None = None, optional: bool = False) -> GitSource:
    return GitSource(locator="owner/repo", url="https://github.com/owner/repo.git", subdir=subdir, optional=optional)


def local(root: Path, *, optional: bool = False, locator: str | None = None) -> LocalSource:
    return LocalSource(locator=locator or str(root), path=root, optional=optional)


def config(skillsets: list[Skillset]) -> Config:
    return Config(skillsets={item.name: item for item in skillsets}, files=(Path("conf.toml"),))


def make_cache(make_skill: WRITE) -> Path:
    return make_skill("cache").parent
