"""Tests for resolving sources into skills."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from skillsets_mcp.cache import source_dir
from skillsets_mcp.catalog import (
    SourceReport,
    discover_skills,
    expand_groups,
    merge_reports,
    resolve_group,
    resolve_skillset,
    source_root,
)
from skillsets_mcp.config import Config, Group, Skillset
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


def test_resolve_group_skips_an_optional_failure(tmp_path: Path) -> None:
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "SKILL.md").write_text("---\nname: other\ndescription: D.\n---\n", encoding="utf-8", newline="\n")
    group = Group(name="g", sources=(local(broken, optional=True), local(tmp_path / "absent", optional=True)))
    reports = resolve_group({group.name: group}, "g", tmp_path)
    assert [report.skipped is not None for report in reports] == [True, True]
    assert reports[0].root == broken
    strict = Group(name="g", sources=(local(broken),))
    with pytest.raises(CatalogError, match="broken"):
        resolve_group({strict.name: strict}, "g", tmp_path)


def test_merge_reports_keeps_the_declaration_order(make_skill: WRITE) -> None:
    root = make_skill("root/a")
    report = SourceReport(group="g", source=local(root.parent), root=root.parent, skills=tuple(discover_skills(root.parent)))
    assert list(merge_reports([report])) == ["a"]


def test_merge_reports_rejects_a_duplicate_across_sources(make_skill: WRITE) -> None:
    first = make_skill("one/same")
    second = make_skill("two/same")
    reports = [
        SourceReport(group="g", source=local(first.parent, locator="first"), root=first.parent, skills=tuple(discover_skills(first.parent))),
        SourceReport(group="g", source=local(second.parent, locator="second"), root=second.parent, skills=tuple(discover_skills(second.parent))),
    ]
    with pytest.raises(CatalogError, match="skill 'same' is provided by both first and second"):
        merge_reports(reports)


def test_merge_reports_rejects_a_duplicate_inside_one_source(tmp_path: Path, make_skill: WRITE) -> None:
    make_skill("root/a/dupe")
    make_skill("root/b/dupe")
    report = SourceReport(group="g", source=local(tmp_path / "root"), root=tmp_path / "root", skills=tuple(discover_skills(tmp_path / "root")))
    with pytest.raises(CatalogError, match="skill 'dupe' is provided twice by"):
        merge_reports([report])


def test_expand_groups_puts_references_first() -> None:
    groups = {
        "top": Group(name="top", sources=(), groups=("mid",)),
        "mid": Group(name="mid", sources=(), groups=("leaf",)),
        "leaf": Group(name="leaf", sources=()),
    }
    assert [group.name for group in expand_groups(groups, ["top"])] == ["leaf", "mid", "top"]


def test_expand_groups_lists_a_shared_dependency_once() -> None:
    groups = {
        "top": Group(name="top", sources=(), groups=("a", "b")),
        "a": Group(name="a", sources=(), groups=("leaf",)),
        "b": Group(name="b", sources=(), groups=("leaf",)),
        "leaf": Group(name="leaf", sources=()),
    }
    assert [group.name for group in expand_groups(groups, ["top"])] == ["leaf", "a", "b", "top"]


def test_resolve_group_expands_references(make_skill: WRITE) -> None:
    first = make_skill("one/a")
    second = make_skill("two/b")
    groups = {
        "leaf": Group(name="leaf", sources=(local(first.parent),)),
        "top": Group(name="top", sources=(local(second.parent),), groups=("leaf",)),
    }
    reports = resolve_group(groups, "top", make_cache(make_skill))
    assert [report.group for report in reports] == ["leaf", "top"]
    assert [skill.name for skill in merge_reports(reports).values()] == ["a", "b"]


def test_resolve_skillset_expands_a_composed_group(make_skill: WRITE) -> None:
    root = make_skill("root/a")
    loaded = config(
        [
            Group(name="leaf", sources=(local(root.parent),)),
            Group(name="top", sources=(), groups=("leaf",)),
        ],
        skillset_groups=("top",),
    )
    assert [skill.name for skill in resolve_skillset(loaded, make_cache(make_skill)).skills] == ["a"]


def test_resolve_skillset_uses_all_groups_by_default(make_skill: WRITE) -> None:
    root = make_skill("root/a")
    loaded = config([Group(name="g", sources=(local(root.parent),))])
    resolution = resolve_skillset(loaded, make_cache(make_skill))
    assert resolution.skillset.name == "p"
    assert [skill.name for skill in resolution.skills] == ["a"]
    assert len(resolution.sources) == 1


def test_resolve_skillset_selects_groups_in_order(make_skill: WRITE) -> None:
    first = make_skill("one/a")
    second = make_skill("two/b")
    loaded = config(
        [
            Group(name="g1", sources=(local(first.parent),)),
            Group(name="g2", sources=(local(second.parent),)),
        ],
        skillset_groups=("g2", "g1"),
    )
    assert [skill.name for skill in resolve_skillset(loaded, make_cache(make_skill)).skills] == ["b", "a"]


def test_resolve_skillset_rejects_a_duplicate_between_groups(make_skill: WRITE) -> None:
    first = make_skill("one/same")
    second = make_skill("two/same")
    loaded = config(
        [
            Group(name="g1", sources=(local(first.parent, locator="first"),)),
            Group(name="g2", sources=(local(second.parent, locator="second"),)),
        ],
    )
    with pytest.raises(CatalogError, match="provided by both first and second"):
        resolve_skillset(loaded, make_cache(make_skill))


def test_resolve_skillset_rejects_an_empty_local_set(tmp_path: Path, make_skill: WRITE) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    loaded = config([Group(name="g", sources=(local(empty),))])
    with pytest.raises(CatalogError, match="resolved to 0 skills$"):
        resolve_skillset(loaded, make_cache(make_skill))


def test_resolve_skillset_hints_at_sync_for_an_empty_git_set(make_skill: WRITE) -> None:
    loaded = config([Group(name="g", sources=(git(optional=True),))])
    with pytest.raises(CatalogError, match="run skillsets-mcp sync"):
        resolve_skillset(loaded, make_cache(make_skill))


def git(*, subdir: str | None = None, optional: bool = False) -> GitSource:
    return GitSource(locator="owner/repo", url="https://github.com/owner/repo.git", subdir=subdir, optional=optional)


def local(root: Path, *, optional: bool = False, locator: str | None = None) -> LocalSource:
    return LocalSource(locator=locator or str(root), path=root, optional=optional)


def config(groups: list[Group], *, skillset_groups: tuple[str, ...] | None = None) -> Config:
    skillset = Skillset(name="p", title="T", description="D.", groups=skillset_groups, path=Path("conf.toml"))
    return Config(groups={group.name: group for group in groups}, skillsets=(skillset,), files=(Path("conf.toml"),))


def make_cache(make_skill: WRITE) -> Path:
    return make_skill("cache").parent
