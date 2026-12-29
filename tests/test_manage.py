"""Tests for dynamic skillset management: API, scopes, files and refusals."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest

from skillsets_mcp import manage
from skillsets_mcp.config import load_config
from skillsets_mcp.errors import ConfigError

WRITE = Callable[..., Path]


def test_create_in_a_project_that_declares_nothing(tmp_path: Path, make_skill: WRITE, mgr: manage.Manager) -> None:
    change = mgr.create_skillset("demo", sources=[skill(tmp_path, make_skill, "skills/one")], title="Demo")
    target = change.path

    assert target == tmp_path / "skillsets.local.toml"
    assert '[skillsets."demo"]' in target.read_text(encoding="utf-8")
    loaded = load_config(manage.declaration.scope_files(tmp_path, tmp_path / "home"))
    assert loaded.skillsets["demo"].title == "Demo"
    assert [source.locator for source in loaded.skillsets["demo"].sources] == ["./skills/one"]


def skill(tmp_path: Path, make_skill: WRITE, relative: str) -> str:
    """A skill below the project root, addressed the way a declaration would."""
    return "./" + make_skill(relative).relative_to(tmp_path).as_posix()


def test_create_appends_to_the_closest_project_file(tmp_path: Path, make_skill: WRITE, mgr: manage.Manager) -> None:
    declared = tmp_path / "skillsets.toml"
    declared.write_text('[skillsets.base]\nsources = ["./skills/one"]\n', encoding="utf-8", newline="\n")
    make_skill("skills/one")

    target = mgr.create_skillset("extra", sources=["./skills/one"]).path

    assert target == declared
    assert sorted(load_config([declared]).skillsets) == ["base", "extra"]


def test_create_user_scope_and_global_alias(tmp_path: Path, make_skill: WRITE, mgr: manage.Manager) -> None:
    make_skill("skills/one")

    user = mgr.create_skillset("mine", sources=["./skills/one"], scope="user").path
    glob = mgr.create_skillset("also-mine", sources=["./skills/one"], scope="global").path

    home = tmp_path / "home"
    assert user == home / ".config" / "skillsets" / "config.toml"
    assert glob == user
    assert sorted(load_config([user]).skillsets) == ["also-mine", "mine"]


def test_create_with_an_explicit_relative_file(tmp_path: Path, make_skill: WRITE, mgr: manage.Manager) -> None:
    make_skill("skills/one")

    target = mgr.create_skillset("demo", sources=["./skills/one"], file=Path("local/extra.toml")).path

    assert target == tmp_path / "local" / "extra.toml"
    assert target.is_file()


def test_create_with_table_form_sources(tmp_path: Path, mgr: manage.Manager) -> None:
    target = mgr.create_skillset(
        "demo",
        sources=[{"path": "gh:acme/lib/skills/x", "ref": "v1", "optional": True, "select": ["x-*"], "exclude": ["x-old"]}],
    ).path

    text = target.read_text(encoding="utf-8")
    assert '"gh:acme/lib/skills/x"' in text
    assert "optional = true" in text
    loaded = load_config([target])
    assert loaded.skillsets["demo"].sources[0].locator == "gh:acme/lib/skills/x@v1"


def test_create_refuses_duplicates_and_empty_tables(tmp_path: Path, make_skill: WRITE, mgr: manage.Manager) -> None:
    make_skill("skills/one")
    mgr.create_skillset("demo", sources=["./skills/one"])

    with pytest.raises(ConfigError, match="already exists"):
        mgr.create_skillset("demo", sources=["./skills/one"])
    with pytest.raises(ConfigError, match="needs 'sources', 'include', or both"):
        mgr.create_skillset("empty")
    with pytest.raises(ConfigError, match="already exists.*edit or delete"):
        mgr.create_skillset("demo", sources=["./skills/one"], file=tmp_path / "skillsets.local.toml")


def test_create_refuses_a_name_the_chosen_file_already_declares(tmp_path: Path, make_skill: WRITE, mgr: manage.Manager) -> None:
    make_skill("skills/one")
    outside = tmp_path / "outside.toml"
    outside.write_text('[skillsets.demo]\nsources = ["./skills/one"]\n', encoding="utf-8", newline="\n")

    with pytest.raises(ConfigError, match="already exists in"):
        mgr.create_skillset("demo", sources=["./skills/one"], file=outside)


def test_create_include_rules(tmp_path: Path, make_skill: WRITE, mgr: manage.Manager) -> None:
    make_skill("skills/one")
    mgr.create_skillset("base", sources=["./skills/one"])

    mgr.create_skillset("demo", include=["base"])
    with pytest.raises(ConfigError, match="cannot include itself"):
        mgr.create_skillset("selfish", include=["selfish"])
    with pytest.raises(ConfigError, match="includes 'base' twice"):
        mgr.create_skillset("twice", include=["base", "base"])
    with pytest.raises(ConfigError, match="includes unknown skillset"):
        mgr.create_skillset("lost", include=["nope"])


def test_create_argument_shapes(tmp_path: Path, mgr: manage.Manager) -> None:
    with pytest.raises(ConfigError, match="must be a list of sources"):
        mgr.create_skillset("demo", sources=cast(Any, "./skills/one"))
    with pytest.raises(ConfigError, match="must be a list of skillset names"):
        mgr.create_skillset("demo", include=cast(Any, "base"))
    with pytest.raises(ConfigError, match="non-empty string"):
        mgr.create_skillset("  ", sources=["./x"])
    with pytest.raises(ConfigError, match="without line breaks"):
        mgr.create_skillset("a\nb", sources=["./x"])
    with pytest.raises(ConfigError, match="'title' must be a string"):
        mgr.create_skillset("demo", sources=["./x"], title=cast(Any, 3))
    with pytest.raises(ConfigError, match="unknown scope"):
        mgr.create_skillset("demo", sources=["./x"], scope=cast(Any, 3))


def test_edit_title_and_description(tmp_path: Path, make_skill: WRITE, mgr: manage.Manager) -> None:
    make_skill("skills/one")
    mgr.create_skillset("demo", sources=["./skills/one"], title="Demo")

    target = mgr.edit_skillset("demo", description="A demo.").path
    loaded = load_config([target])
    assert loaded.skillsets["demo"].description == "A demo."
    assert loaded.skillsets["demo"].title == "Demo"

    target = mgr.edit_skillset("demo", title="").path
    assert load_config([target]).skillsets["demo"].title == ""

    with pytest.raises(ConfigError, match="nothing to edit"):
        mgr.edit_skillset("demo")
    with pytest.raises(ConfigError, match="'description' must be a string"):
        mgr.edit_skillset("demo", description=cast(Any, 3))
    with pytest.raises(ConfigError, match="is not defined in the project scope"):
        mgr.edit_skillset("nope", title="Nope")


def test_edit_in_the_wrong_scope_says_where_it_is(tmp_path: Path, make_skill: WRITE, mgr: manage.Manager) -> None:
    make_skill("skills/one")
    mgr.create_skillset("mine", sources=["./skills/one"], scope="user")

    with pytest.raises(ConfigError, match="pass --scope user"):
        mgr.edit_skillset("mine", title="Mine", scope="project")


def test_edit_winning_definition_file_when_shadowed(tmp_path: Path, make_skill: WRITE, mgr: manage.Manager) -> None:
    make_skill("skills/one")
    make_skill("skills/two")
    (tmp_path / "skillsets.toml").write_text('[skillsets.demo]\nsources = ["./skills/one"]\n', encoding="utf-8", newline="\n")
    (tmp_path / "skillsets.local.toml").write_text('[skillsets.demo]\nsources = ["./skills/two"]\n', encoding="utf-8", newline="\n")

    target = mgr.add_source("demo", "./skills/one").path

    assert target == tmp_path / "skillsets.local.toml"
    loaded = load_config(manage.declaration.scope_files(tmp_path, tmp_path / "home"))
    assert [source.locator for source in loaded.skillsets["demo"].sources] == ["./skills/two", "./skills/one"]


def test_delete_removes_the_table_and_then_the_file(tmp_path: Path, make_skill: WRITE, mgr: manage.Manager) -> None:
    make_skill("skills/one")
    mgr.create_skillset("demo", sources=["./skills/one"])
    mgr.create_skillset("extra", sources=["./skills/one"])

    target = mgr.delete_skillset("demo").path
    assert sorted(load_config([target]).skillsets) == ["extra"]

    target = mgr.delete_skillset("extra").path
    assert not target.exists()


def test_delete_of_an_included_skillset_is_rolled_back(tmp_path: Path, make_skill: WRITE, mgr: manage.Manager) -> None:
    make_skill("skills/one")
    mgr.create_skillset("base", sources=["./skills/one"])
    mgr.create_skillset("demo", include=["base"])
    path = tmp_path / "skillsets.local.toml"
    before = path.read_text(encoding="utf-8")

    with pytest.raises(ConfigError, match="rolled back"):
        mgr.delete_skillset("base")

    assert path.read_text(encoding="utf-8") == before


def test_add_and_remove_source(tmp_path: Path, make_skill: WRITE, mgr: manage.Manager) -> None:
    make_skill("skills/one")
    make_skill("skills/two")
    mgr.create_skillset("demo", sources=["./skills/one"])
    mgr.create_skillset("base", sources=["./skills/two"])

    mgr.add_source("demo", "gh:acme/lib/skills/x")
    with pytest.raises(ConfigError, match="already has source"):
        mgr.add_source("demo", "gh:acme/lib/skills/x")
    with pytest.raises(ConfigError, match="has no source"):
        mgr.remove_source("demo", "./skills/absent")

    mgr.add_include("demo", "base")
    mgr.remove_source("demo", "./skills/one")
    loaded = load_config(manage.declaration.scope_files(tmp_path, tmp_path / "home"))
    assert loaded.skillsets["demo"].include == ("base",)
    assert [source.locator for source in loaded.skillsets["demo"].sources] == ["gh:acme/lib/skills/x"]


def test_remove_last_source_without_include_is_refused(tmp_path: Path, make_skill: WRITE, mgr: manage.Manager) -> None:
    make_skill("skills/one")
    mgr.create_skillset("demo", sources=["./skills/one"])

    with pytest.raises(ConfigError, match="delete the skillset instead"):
        mgr.remove_source("demo", "./skills/one")


def test_add_and_remove_include(tmp_path: Path, make_skill: WRITE, mgr: manage.Manager) -> None:
    make_skill("skills/one")
    mgr.create_skillset("base", sources=["./skills/one"])
    mgr.create_skillset("demo", sources=["./skills/one"])

    mgr.add_include("demo", "base")
    with pytest.raises(ConfigError, match="already includes"):
        mgr.add_include("demo", "base")
    with pytest.raises(ConfigError, match="cannot include unknown skillset"):
        mgr.add_include("demo", "nope")
    with pytest.raises(ConfigError, match="cannot include itself"):
        mgr.add_include("demo", "demo")

    mgr.remove_include("demo", "base")
    with pytest.raises(ConfigError, match="does not include"):
        mgr.remove_include("demo", "base")


def test_remove_last_include_without_sources_is_refused(tmp_path: Path, make_skill: WRITE, mgr: manage.Manager) -> None:
    make_skill("skills/one")
    mgr.create_skillset("base", sources=["./skills/one"])
    mgr.create_skillset("demo", include=["base"])

    with pytest.raises(ConfigError, match="delete the skillset instead"):
        mgr.remove_include("demo", "base")


def test_a_cycle_is_rolled_back(tmp_path: Path, make_skill: WRITE, mgr: manage.Manager) -> None:
    make_skill("skills/one")
    mgr.create_skillset("a", sources=["./skills/one"])
    mgr.create_skillset("b", include=["a"])
    path = tmp_path / "skillsets.local.toml"
    before = path.read_text(encoding="utf-8")

    with pytest.raises(ConfigError, match="form a cycle"):
        mgr.add_include("a", "b")

    assert path.read_text(encoding="utf-8") == before


def test_only_the_touched_table_is_rewritten(tmp_path: Path, mgr: manage.Manager) -> None:
    one = tmp_path / "skills" / "one"
    one.mkdir(parents=True)
    (one / "SKILL.md").write_text("---\nname: one\ndescription: One.\n---\n\nBody.\n", encoding="utf-8", newline="\n")
    path = tmp_path / "skillsets.toml"
    path.write_text(
        "# a comment that must survive\n"
        '[backends.mirror]\nurl = "https://example.invalid/{owner}/{repo}.git"\n\n'
        '[skillsets.demo]\n# demo comment\nsources = ["./skills/one"]\n\n'
        '[skillsets.other]\nsources = ["./skills/one"]\n',
        encoding="utf-8",
        newline="\n",
    )

    mgr.add_source("demo", "gh:acme/lib/skills/x")

    text = path.read_text(encoding="utf-8")
    assert "# a comment that must survive" in text
    assert "[backends.mirror]" in text
    assert '[skillsets.other]\nsources = ["./skills/one"]' in text
    assert "gh:acme/lib/skills/x" in text


def test_a_preexisting_break_elsewhere_does_not_veto_an_edit(tmp_path: Path, make_skill: WRITE, mgr: manage.Manager) -> None:
    make_skill("skills/one")
    path = tmp_path / "skillsets.toml"
    path.write_text(
        '[skillsets.demo]\nsources = ["./skills/one"]\n\n[skillsets.broken]\ninclude = ["nope"]\n',
        encoding="utf-8",
        newline="\n",
    )

    target = mgr.add_source("demo", "gh:acme/lib/skills/x").path

    assert "gh:acme/lib/skills/x" in target.read_text(encoding="utf-8")


def test_create_include_against_a_broken_configuration(tmp_path: Path, make_skill: WRITE, mgr: manage.Manager) -> None:
    make_skill("skills/one")
    (tmp_path / "skillsets.toml").write_text(
        '[skillsets.base]\nsources = ["./skills/one"]\n\n[skillsets.broken]\ninclude = ["nope"]\n',
        encoding="utf-8",
        newline="\n",
    )
    fresh = tmp_path / "fresh.toml"

    target = mgr.create_skillset("demo", include=["base"], file=fresh).path

    assert target == fresh
    assert '[skillsets."demo"]' in fresh.read_text(encoding="utf-8")


def test_malformed_files_are_refused(tmp_path: Path, mgr: manage.Manager) -> None:
    tool = tmp_path / "tool.toml"
    tool.write_text("[tool]\nx = 1\n", encoding="utf-8", newline="\n")
    with pytest.raises(ConfigError, match="unknown key"):
        mgr.create_skillset("demo", sources=["./x"], file=tool)

    scalar = tmp_path / "scalar.toml"
    scalar.write_text("skillsets = 3\n", encoding="utf-8", newline="\n")
    with pytest.raises(ConfigError, match="must be a table"):
        mgr.create_skillset("demo", sources=["./x"], file=scalar)

    broken = tmp_path / "broken.toml"
    broken.write_text("nope = [\n", encoding="utf-8", newline="\n")
    with pytest.raises(ConfigError, match="broken.toml"):
        mgr.create_skillset("demo", sources=["./x"], file=broken)

    odd = tmp_path / "odd.toml"
    odd.write_text('[skillsets.demo]\nsources = "./skills/one"\n', encoding="utf-8", newline="\n")
    with pytest.raises(ConfigError, match="'sources' must be a list"):
        mgr.add_source("demo", "./skills/two", file=odd)

    odd_table = tmp_path / "odd-table.toml"
    odd_table.write_text("[skillsets]\ndemo = 3\n", encoding="utf-8", newline="\n")
    with pytest.raises(ConfigError, match="must be a table"):
        mgr.edit_skillset("demo", title="Demo", file=odd_table)

    missing = tmp_path / "missing.toml"
    missing.write_text('[skillsets.other]\nsources = ["./x"]\n', encoding="utf-8", newline="\n")
    with pytest.raises(ConfigError, match="is not defined in"):
        mgr.edit_skillset("demo", title="Demo", file=missing)


def test_unknown_table_keys_survive_a_rewrite(tmp_path: Path, make_skill: WRITE, mgr: manage.Manager) -> None:
    make_skill("skills/one")
    path = tmp_path / "skillsets.toml"
    path.write_text('[skillsets.demo]\ncount = 3\nsources = ["./skills/one"]\n', encoding="utf-8", newline="\n")

    mgr.edit_skillset("demo", title="Demo")

    assert "count = 3" in path.read_text(encoding="utf-8")


def test_unrenderable_values_are_refused(tmp_path: Path, make_skill: WRITE, mgr: manage.Manager) -> None:
    make_skill("skills/one")
    path = tmp_path / "skillsets.toml"
    path.write_text('[skillsets.demo]\nwhen = 2026-01-01\nsources = ["./skills/one"]\n', encoding="utf-8", newline="\n")

    with pytest.raises(ConfigError, match="cannot render"):
        mgr.edit_skillset("demo", title="Demo")


def test_source_spec_forms() -> None:
    assert manage.source_spec("./x") == "./x"
    assert manage.source_spec("./x", ref="v1") == {"path": "./x", "ref": "v1"}
    assert manage.source_spec("./x", optional=True) == {"path": "./x", "optional": True}
    assert manage.source_spec("./x", kind="skillsets") == {"path": "./x", "kind": "skillsets"}
    assert manage.source_spec("./x", select=["a"], exclude=["b"]) == {"path": "./x", "select": ["a"], "exclude": ["b"]}


def test_functions_without_a_manager(tmp_path: Path, fake_home: Path, make_skill: WRITE) -> None:
    """The module-level functions take cwd/home explicitly; Manager is only a binding."""
    make_skill("skills/one")

    target = manage.create_skillset("demo", sources=["./skills/one"], cwd=tmp_path, home=fake_home).path
    assert manage.target_file(skillset="demo", cwd=tmp_path, home=fake_home) == target
    assert manage.target_file(scope="user", cwd=tmp_path, home=fake_home) == fake_home / ".config" / "skillsets" / "config.toml"
    with pytest.raises(ConfigError, match="unknown scope"):
        manage.target_file(scope="everywhere", cwd=tmp_path, home=fake_home)
    with pytest.raises(ConfigError, match="is not defined"):
        manage.target_file(skillset="nope", cwd=tmp_path, home=fake_home)


def test_delete_with_an_explicit_file_outside_discovery(tmp_path: Path, make_skill: WRITE, mgr: manage.Manager) -> None:
    make_skill("skills/one")
    elsewhere = tmp_path / "elsewhere" / "mine.toml"
    mgr.create_skillset("demo", sources=["./skills/one"], file=elsewhere)

    target = mgr.delete_skillset("demo", file=elsewhere).path

    assert target == elsewhere
    assert not elsewhere.exists()


def test_remove_last_source_keeps_include(tmp_path: Path, make_skill: WRITE, mgr: manage.Manager) -> None:
    make_skill("skills/one")
    mgr.create_skillset("demo", sources=["./skills/one"])
    mgr.create_skillset("base", sources=["gh:acme/lib/skills/x"])
    mgr.add_include("demo", "base")

    mgr.remove_source("demo", "./skills/one")

    text = (tmp_path / "skillsets.local.toml").read_text(encoding="utf-8")
    assert "sources" not in text.split('[skillsets."demo"]', 1)[1].split("[skillsets", 1)[0]
    assert 'include = ["base"]' in text


def test_remove_one_of_two_includes(tmp_path: Path, make_skill: WRITE, mgr: manage.Manager) -> None:
    make_skill("skills/one")
    mgr.create_skillset("demo", sources=["./skills/one"])
    mgr.create_skillset("base", sources=["gh:acme/lib/skills/x"])
    mgr.create_skillset("extra", sources=["gh:acme/lib/skills/y"])
    mgr.add_include("demo", "base")
    mgr.add_include("demo", "extra")

    mgr.remove_include("demo", "base")

    text = (tmp_path / "skillsets.local.toml").read_text(encoding="utf-8")
    assert 'include = ["extra"]' in text


def test_create_skips_a_broken_file_when_naming_duplicates(tmp_path: Path) -> None:
    (tmp_path / "skillsets.toml").write_text("broken = [", encoding="utf-8")
    (tmp_path / "skillsets.local.toml").write_text('[skillsets."real"]\nsources = ["gh:acme/lib/skills/x"]\n', encoding="utf-8")

    target = tmp_path / "fresh.toml"
    manage.Manager(tmp_path, tmp_path).create_skillset("demo", sources=["gh:acme/lib/skills/y"], include=["real"], file=target)

    assert target.is_file()


def test_write_validated_unlinks_a_new_file_on_rollback(tmp_path: Path) -> None:
    path = tmp_path / "fresh.toml"

    text = '[skillsets."x"]\nsources = ["./skills/one"]\ninclude = ["ghost"]\n'
    with pytest.raises(ConfigError, match="rolled back"):
        manage._write_validated(path, text, cwd=tmp_path, home=tmp_path, before_ok=True)

    assert not path.exists()


def test_delete_first_table_of_two(tmp_path: Path, make_skill: WRITE, mgr: manage.Manager) -> None:
    make_skill("skills/one")
    (tmp_path / "skillsets.local.toml").write_text(
        '[skillsets."first"]\nsources = ["./skills/one"]\n\n[skillsets."second"]\nsources = ["gh:acme/lib/skills/x"]\n',
        encoding="utf-8",
    )

    mgr.delete_skillset("first")

    text = (tmp_path / "skillsets.local.toml").read_text(encoding="utf-8")
    assert text.startswith('[skillsets."second"]')
    assert "first" not in text


def test_lstrip_blank_skips_leading_blank_lines() -> None:
    assert manage._lstrip_blank(["", "  ", "[skillsets.x]"]) == ["[skillsets.x]"]


def test_preview_and_dry_run_leave_the_target_untouched(tmp_path: Path, make_skill: WRITE, mgr: manage.Manager) -> None:
    make_skill("skills/one")
    path = tmp_path / "skillsets.local.toml"

    preview = mgr.create_skillset("demo", sources=["./skills/one"], dry_run=True)

    assert preview.path == path
    assert preview.changed
    assert preview.before == ""
    assert '[skillsets."demo"]' in preview.after
    assert "--- " in preview.diff()
    assert "+++ " in preview.diff()
    assert not path.exists()

    mgr.create_skillset("demo", sources=["./skills/one"])
    before = path.read_text(encoding="utf-8")
    unchanged = mgr.edit_skillset("demo", title="", dry_run=True)
    assert not unchanged.changed
    assert unchanged.diff() == ""
    assert path.read_text(encoding="utf-8") == before


def test_dry_run_creates_and_removes_missing_parent_directories(tmp_path: Path, mgr: manage.Manager) -> None:
    target = tmp_path / "nested" / "deeper" / "mine.toml"

    change = mgr.create_skillset("demo", sources=["gh:acme/lib/skills/x"], file=target, dry_run=True)

    assert change.path == target
    assert not target.exists()
    assert not target.parent.exists()


def test_dry_run_validates_the_merged_configuration(tmp_path: Path, make_skill: WRITE, mgr: manage.Manager) -> None:
    make_skill("skills/one")
    mgr.create_skillset("base", sources=["./skills/one"])
    mgr.create_skillset("demo", include=["base"])
    path = tmp_path / "skillsets.local.toml"
    before = path.read_text(encoding="utf-8")

    with pytest.raises(ConfigError, match="rolled back"):
        mgr.delete_skillset("base", dry_run=True)
    assert path.read_text(encoding="utf-8") == before


def test_dry_run_skips_merged_validation_when_config_is_already_broken(tmp_path: Path, make_skill: WRITE, mgr: manage.Manager) -> None:
    make_skill("skills/one")
    (tmp_path / "skillsets.toml").write_text("broken = [", encoding="utf-8")
    fresh = tmp_path / "fresh.toml"

    change = mgr.create_skillset("demo", sources=["./skills/one"], file=fresh, dry_run=True)

    assert change.changed
    assert not fresh.exists()


def test_candidate_validation_without_text_on_an_unrelated_path(tmp_path: Path) -> None:
    path = tmp_path / "fresh.toml"

    manage._validate_candidate(path, "", cwd=tmp_path, home=tmp_path, before_ok=True)

    assert not path.exists()


def test_change_path_is_the_file_to_use(tmp_path: Path) -> None:
    change = manage.Change(path=tmp_path / "x.toml", before="a\n", after="b\n")

    assert change.changed
    assert change.diff().startswith("--- ")


@pytest.fixture
def mgr(tmp_path: Path, fake_home: Path) -> manage.Manager:
    return manage.Manager(cwd=tmp_path, home=fake_home)


def test_render_entry_keeps_unknown_source_keys() -> None:
    rendered = manage._render_entry({"path": "gh:acme/lib", "colour": "red"})

    assert 'path = "gh:acme/lib"' in rendered
    assert 'colour = "red"' in rendered
