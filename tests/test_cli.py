"""Tests for the command line interface."""

from __future__ import annotations

import dataclasses
import json
import runpy
import shutil
import sys
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, cast

import pytest

from skillsets_mcp import __version__
from skillsets_mcp import install as installer
from skillsets_mcp import sync as sync_module
from skillsets_mcp.cache import LockEntry, source_dir, write_lock
from skillsets_mcp.cli import commands
from skillsets_mcp.cli.app import app, main
from skillsets_mcp.config import load_config
from skillsets_mcp.errors import CatalogError, ConfigError, SyncError
from skillsets_mcp.sources import GitSource, SkillSource
from skillsets_mcp.sync import SyncResult

WRITE = Callable[..., Path]
#: What a git source that was never synced reports; `--list` shows the resolver's own words.
UNSYNCED = "source 'https://github.com/acme/lib/skills' is not synced — run skillsets-mcp sync"


TWO_REFS = """
[skillsets.g]
sources = [
  { path = "gh:acme/lib", ref = "v1" },
  { path = "gh:acme/lib", ref = "v2" },
]
"""


class Recorder:
    """Stand-in for the FastMCP server, recording how it was asked to run."""

    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def run(self, **kwargs: object) -> None:
        self.calls.append(kwargs)


def test_catalog(tmp_path: Path, skills_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write(tmp_path / "conf.toml", config_text(skills_root))
    run("catalog", "--config", str(path))
    out = capsys.readouterr().out
    assert "skillset test — 3 skills" in out
    assert "alpha-only" in out
    assert "shared" in out


def test_catalog_selects_a_named_skillset(tmp_path: Path, skills_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write(tmp_path / "conf.toml", multi_config(skills_root))
    run("catalog", "--config", str(path), "--skillset", "small")
    out = capsys.readouterr().out
    assert "skillset small — 2 skills" in out
    assert "alpha-only" in out
    assert "beta-only" not in out


def test_catalog_serves_an_included_skillset(tmp_path: Path, skills_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A skillset another one includes is still servable on its own."""
    path = write(tmp_path / "conf.toml", multi_config(skills_root))
    run("catalog", "--config", str(path), "--skillset", "shared")
    assert "skillset shared — 1 skills" in capsys.readouterr().out


def test_check_lists_every_skillset(tmp_path: Path, skills_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write(tmp_path / "conf.toml", multi_config(skills_root))
    run("check", "--config", str(path))
    out = capsys.readouterr().out
    assert "skillset small — 2 skills" in out
    assert "skillset large — 3 skills" in out


def test_catalog_rejects_an_unknown_skillset(tmp_path: Path, skills_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write(tmp_path / "conf.toml", config_text(skills_root))
    run_fail("catalog", "--config", str(path), "--skillset", "nope")
    assert "unknown skillset 'nope'" in capsys.readouterr().err


def test_catalog_needs_a_choice_between_roots(tmp_path: Path, skills_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write(tmp_path / "conf.toml", multi_config(skills_root))
    run_fail("catalog", "--config", str(path))
    assert "several skillsets can be served (large, small)" in capsys.readouterr().err


def test_catalog_rejects_a_missing_configuration(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run_fail("catalog", "--config", str(tmp_path / "absent.toml"))
    assert "error: config path does not exist" in capsys.readouterr().err


def test_configuration_from_the_environment(tmp_path: Path, skills_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    path = write(tmp_path / "conf.toml", config_text(skills_root))
    monkeypatch.setenv("SKILLSETS_CONFIG", str(path))
    run("catalog")
    assert "skillset test — 3 skills" in capsys.readouterr().out


def test_catalog_uses_the_configuration_discovered_from_the_working_directory(
    tmp_path: Path, skills_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    write(project / "skillsets.local.toml", config_text(skills_root))
    monkeypatch.chdir(project)
    run("catalog")
    assert "skillset test — 3 skills" in capsys.readouterr().out


def test_catalog_uses_a_skillsets_directory_in_the_working_directory(
    tmp_path: Path, skills_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A project that splits its skillsets across a directory needs no `--config`."""
    project = tmp_path / "project"
    (project / "skillsets").mkdir(parents=True)
    write(project / "skillsets" / "test.toml", config_text(skills_root))
    monkeypatch.chdir(project)
    run("catalog")
    assert "skillset test — 3 skills" in capsys.readouterr().out


def test_catalog_merges_the_directory_and_the_single_file(
    tmp_path: Path, skills_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A project that keeps both spellings is read once, and the closer definition wins."""
    project = tmp_path / "project"
    (project / "skillsets").mkdir(parents=True)
    write(project / "skillsets" / "test.toml", config_text(skills_root))
    write(project / "skillsets.toml", '[skillsets.test]\nsources = ["."]\n')
    monkeypatch.chdir(project)
    run("catalog")
    captured = capsys.readouterr()
    assert "skillset test — 3 skills" in captured.out
    assert "is shadowed by a closer definition" in captured.err


def test_catalog_warns_about_a_shadowed_definition(tmp_path: Path, skills_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    first = write(tmp_path / "a.toml", config_text(skills_root))
    second = write(tmp_path / "b.toml", '[skillsets.test]\nsources = ["."]\n')
    run("catalog", "--config", str(first), "--config", str(second))
    assert "is shadowed by a closer definition" in capsys.readouterr().err


def test_serve_stdio(tmp_path: Path, skills_root: Path, stub: Recorder, capsys: pytest.CaptureFixture[str]) -> None:
    path = write(tmp_path / "conf.toml", config_text(skills_root))
    run("serve", "--config", str(path))
    assert stub.calls == [{"transport": "stdio"}]
    assert "serving 3 skills for skillset test over stdio" in capsys.readouterr().err


def test_serve_http(tmp_path: Path, skills_root: Path, stub: Recorder) -> None:
    path = write(tmp_path / "conf.toml", config_text(skills_root))
    run("serve", "--config", str(path), "--transport", "http", "--port", "9001")
    assert stub.calls == [{"transport": "http", "host": "127.0.0.1", "port": 9001}]


def test_serve_warns_about_a_shadowed_definition(tmp_path: Path, skills_root: Path, stub: Recorder, capsys: pytest.CaptureFixture[str]) -> None:
    first = write(tmp_path / "a.toml", config_text(skills_root))
    second = write(tmp_path / "b.toml", '[skillsets.test]\nsources = ["."]\n')
    run("serve", "--config", str(first), "--config", str(second))
    assert "is shadowed by a closer definition" in capsys.readouterr().err


def test_serve_reports_an_optional_skip(tmp_path: Path, skills_root: Path, stub: Recorder, capsys: pytest.CaptureFixture[str]) -> None:
    text = f"""
[skillsets.optional]
sources = [{{ path = "{(tmp_path / "absent").as_posix()}", optional = true }}]

[skillsets.test]
sources = ["{skills_root.as_posix()}"]
title = "Test Writer"
description = "A test skillset."
include = ["optional"]
"""
    path = write(tmp_path / "conf.toml", text)
    run("serve", "--config", str(path))
    assert stub.calls == [{"transport": "stdio"}]
    assert "skipped optional" in capsys.readouterr().err


def test_serve_rejects_a_broken_configuration(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write(tmp_path / "conf.toml", "nope = [")
    run_fail("serve", "--config", str(path))
    assert "error:" in capsys.readouterr().err


def test_serve_clones_a_missing_source_on_first_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stub: Recorder, capsys: pytest.CaptureFixture[str]
) -> None:
    """A host starting `serve` on a fresh machine must not need a manual `sync` first."""
    cache = tmp_path / "cache"
    path = write(tmp_path / "conf.toml", '[skillsets.test]\nsources = ["gh:acme/lib/skills"]\n')
    cloned: list[str] = []

    def fake_ensure(source: GitSource, target: Path, **_kwargs: object) -> None:
        cloned.append(source.locator)
        (target / ".git").mkdir(parents=True)
        write(target / "skills" / "fresh" / "SKILL.md", "---\nname: fresh\ndescription: A fresh skill.\n---\n")

    monkeypatch.setattr(commands, "ensure_cached", fake_ensure)
    run("serve", "--config", str(path), "--cache", str(cache))
    assert cloned == ["gh:acme/lib/skills"]
    assert stub.calls == [{"transport": "stdio"}]
    assert "serving 1 skills for skillset test over stdio" in capsys.readouterr().err


def test_catalog_clones_a_missing_source_on_first_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    cache = tmp_path / "cache"
    path = write(tmp_path / "conf.toml", '[skillsets.test]\nsources = ["gh:acme/lib/skills"]\n')
    cloned: list[str] = []

    def fake_ensure(source: GitSource, target: Path, **_kwargs: object) -> None:
        cloned.append(source.locator)
        (target / ".git").mkdir(parents=True)
        write(target / "skills" / "fresh" / "SKILL.md", "---\nname: fresh\ndescription: A fresh skill.\n---\n")

    monkeypatch.setattr(commands, "ensure_cached", fake_ensure)
    run("catalog", "--config", str(path), "--cache", str(cache))
    assert cloned == ["gh:acme/lib/skills"]
    out = capsys.readouterr().out
    assert "skillset test — 1 skills" in out
    assert "fresh" in out


def test_serve_never_updates_a_cached_checkout(
    tmp_path: Path, make_skill: WRITE, monkeypatch: pytest.MonkeyPatch, stub: Recorder, capsys: pytest.CaptureFixture[str]
) -> None:
    """An existing checkout is served without a fetch, so a synced machine works offline."""
    cache = tmp_path / "cache"
    path = write(tmp_path / "conf.toml", '[skillsets.test]\nsources = ["gh:acme/lib/skills"]\n')
    source = load_config([path]).skillsets["test"].sources[0]
    assert isinstance(source, GitSource)
    seed_checkout(cache, tmp_path, source, make_skill, "cached")

    def fail(*args: object, **kwargs: object) -> str:
        raise AssertionError("an existing checkout must not be fetched")

    monkeypatch.setattr(sync_module, "materialise", fail)
    run("serve", "--config", str(path), "--cache", str(cache))
    assert stub.calls == [{"transport": "stdio"}]
    assert "serving 1 skills for skillset test over stdio" in capsys.readouterr().err


def test_serve_bootstraps_a_remote_configuration_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stub: Recorder, capsys: pytest.CaptureFixture[str]
) -> None:
    """A repository named as the configuration is cloned before it is read."""
    cache = tmp_path / "cache"
    cloned: list[str] = []

    def fake_ensure(source: GitSource, target: Path, **_kwargs: object) -> None:
        cloned.append(source.locator)
        (target / ".git").mkdir(parents=True)
        if source.locator == "gh:acme/lib":
            write(target / "skillsets.toml", '[skillsets.remote]\nsources = ["gh:acme/data/skills"]\n')
        else:
            write(target / "skills" / "remote-skill" / "SKILL.md", "---\nname: remote-skill\ndescription: A remote skill.\n---\n")

    monkeypatch.setattr(commands, "ensure_cached", fake_ensure)
    run("serve", "--config", "gh:acme/lib", "--cache", str(cache))
    assert cloned == ["gh:acme/lib", "gh:acme/data/skills"]
    assert stub.calls == [{"transport": "stdio"}]


def test_serve_clones_the_sources_of_a_remote_declaration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stub: Recorder, capsys: pytest.CaptureFixture[str]
) -> None:
    """A `kind = "skillsets"` source brings the repositories its selected skillsets name."""
    cache = tmp_path / "cache"
    path = write(
        tmp_path / "conf.toml",
        '[skillsets.test]\nsources = [{ path = "gh:acme/lib", kind = "skillsets", select = "leaf" }]\n',
    )
    cloned: list[str] = []

    def fake_ensure(source: GitSource, target: Path, **_kwargs: object) -> None:
        cloned.append(source.locator)
        (target / ".git").mkdir(parents=True)
        if source.locator == "gh:acme/lib":
            write(
                target / "skillsets.toml",
                '[skillsets.leaf]\nsources = ["gh:acme/inner/skills"]\n\n[skillsets.other]\nsources = ["gh:acme/unused/skills"]\n',
            )
        else:
            write(target / "skills" / "inner" / "SKILL.md", "---\nname: inner\ndescription: An inner skill.\n---\n")

    monkeypatch.setattr(commands, "ensure_cached", fake_ensure)
    run("serve", "--config", str(path), "--cache", str(cache))
    assert cloned == ["gh:acme/lib", "gh:acme/inner/skills"]
    assert stub.calls == [{"transport": "stdio"}]
    assert "serving 1 skills" in capsys.readouterr().err


def test_serve_leaves_a_circular_remote_declaration_to_the_resolver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cache = tmp_path / "cache"
    path = write(
        tmp_path / "conf.toml",
        '[skillsets.test]\nsources = [{ path = "gh:acme/loop", kind = "skillsets" }]\n',
    )

    def fake_ensure(source: GitSource, target: Path, **_kwargs: object) -> None:
        (target / ".git").mkdir(parents=True, exist_ok=True)
        write(target / "skillsets.toml", '[skillsets.leaf]\nsources = [{ path = "gh:acme/loop", kind = "skillsets" }]\n')

    monkeypatch.setattr(commands, "ensure_cached", fake_ensure)
    run_fail("serve", "--config", str(path), "--cache", str(cache))
    assert "remote skillset sources form a cycle" in capsys.readouterr().err


def test_serve_leaves_a_missing_remote_declaration_to_the_resolver(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    cache = tmp_path / "cache"
    path = write(
        tmp_path / "conf.toml",
        '[skillsets.test]\nsources = [{ path = "gh:acme/empty", kind = "skillsets" }]\n',
    )

    def fake_ensure(source: GitSource, target: Path, **_kwargs: object) -> None:
        (target / ".git").mkdir(parents=True)

    monkeypatch.setattr(commands, "ensure_cached", fake_ensure)
    run_fail("serve", "--config", str(path), "--cache", str(cache))
    assert "does not advertise a skillsets configuration" in capsys.readouterr().err


def test_serve_leaves_a_broken_remote_declaration_to_the_resolver(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    cache = tmp_path / "cache"
    path = write(
        tmp_path / "conf.toml",
        '[skillsets.test]\nsources = [{ path = "gh:acme/broken", kind = "skillsets" }]\n',
    )

    def fake_ensure(source: GitSource, target: Path, **_kwargs: object) -> None:
        (target / ".git").mkdir(parents=True)
        write(target / "skillsets.toml", '[skillsets.leaf]\nsources = ["./skills"]\nunknown = true\n')

    monkeypatch.setattr(commands, "ensure_cached", fake_ensure)
    run_fail("serve", "--config", str(path), "--cache", str(cache))
    assert "source 'gh:acme/broken'" in capsys.readouterr().err


def test_check_counts(tmp_path: Path, skills_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write(tmp_path / "conf.toml", config_text(skills_root))
    run("check", "--config", str(path))
    out = capsys.readouterr().out
    assert "1 skillset(s) from 1 file(s)" in out
    assert "skillset test (from" in out
    assert "skillset test — 3 skills" in out
    assert "shared" in out


def test_check_reports_shadowed_skillsets(tmp_path: Path, skills_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    first = write(tmp_path / "a.toml", config_text(skills_root))
    second = write(tmp_path / "b.toml", '[skillsets.test]\nsources = ["."]\n')
    run("check", "--config", str(first), "--config", str(second))
    err = capsys.readouterr().err
    assert "skillset 'test'" in err
    assert "is shadowed by a closer definition" in err
    assert str(second) in err


def test_check_reports_duplicate_skills(tmp_path: Path, make_skill: WRITE, capsys: pytest.CaptureFixture[str]) -> None:
    first = make_skill("one/same")
    second = make_skill("two/same")
    text = f"""
[skillsets.one]
sources = ["{first.parent.as_posix()}"]

[skillsets.two]
sources = ["{second.parent.as_posix()}"]

[skillsets.test]
include = ["one", "two"]
"""
    path = write(tmp_path / "conf.toml", text)
    run_fail("check", "--config", str(path))
    err = capsys.readouterr().err
    assert "error: skill 'same' is provided by both" in err


def test_check_reports_an_empty_skillset(tmp_path: Path, make_skill: WRITE, capsys: pytest.CaptureFixture[str]) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    text = f"""
[skillsets.g]
sources = [{{ path = "{empty.as_posix()}", optional = true }}]

[skillsets.test]
include = ["g"]
"""
    path = write(tmp_path / "conf.toml", text)
    run_fail("check", "--config", str(path))
    err = capsys.readouterr().err
    assert "error: skillset 'test' resolved to 0 skills" in err


def test_check_reports_a_missing_configuration(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run_fail("check", "--config", str(tmp_path / "absent.toml"))
    assert "error: config path does not exist" in capsys.readouterr().err


def test_check_reports_a_failed_skillset(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    text = f"""
[skillsets.g]
sources = ["{(tmp_path / "absent").as_posix()}"]

[skillsets.test]
include = ["g"]
"""
    path = write(tmp_path / "conf.toml", text)
    run_fail("check", "--config", str(path))
    err = capsys.readouterr().err
    assert "error: source" in err
    assert "does not exist" in err
    assert "cannot be resolved: g failed" in err


def test_check_accepts_a_composed_skillset(tmp_path: Path, make_skill: WRITE, capsys: pytest.CaptureFixture[str]) -> None:
    alpha = make_skill("one/alpha")
    beta = make_skill("two/beta")
    text = f"""
[skillsets.base]
sources = ["{alpha.parent.as_posix()}"]

[skillsets.top]
include = ["base"]
sources = ["{beta.parent.as_posix()}"]

[skillsets.test]
include = ["top"]
"""
    path = write(tmp_path / "conf.toml", text)
    run("check", "--config", str(path))
    captured = capsys.readouterr()
    assert "skillset test — 2 skills" in captured.out
    assert "provided twice" not in captured.err


def test_check_accepts_a_diamond(tmp_path: Path, make_skill: WRITE, capsys: pytest.CaptureFixture[str]) -> None:
    """A skillset two others include contributes once, so no skill is counted twice."""
    shared = make_skill("shared/c")
    first = make_skill("one/a")
    second = make_skill("two/b")
    text = f"""
[skillsets.leaf]
sources = ["{shared.parent.as_posix()}"]

[skillsets.a]
include = ["leaf"]
sources = ["{first.parent.as_posix()}"]

[skillsets.b]
include = ["leaf"]
sources = ["{second.parent.as_posix()}"]

[skillsets.top]
include = ["a", "b"]
"""
    path = write(tmp_path / "conf.toml", text)
    run("check", "--config", str(path))
    captured = capsys.readouterr()
    assert "skillset top — 3 skills" in captured.out
    assert "provided twice" not in captured.err


def test_check_prints_a_shared_failure_once(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    text = f"""
[skillsets.base]
sources = ["{(tmp_path / "absent").as_posix()}"]

[skillsets.top]
include = ["base"]
"""
    path = write(tmp_path / "conf.toml", text)
    run_fail("check", "--config", str(path))
    err = capsys.readouterr().err
    assert err.count("does not exist") == 1


def test_check_reports_a_duplicate_inside_a_skillset(tmp_path: Path, make_skill: WRITE, capsys: pytest.CaptureFixture[str]) -> None:
    first = make_skill("one/same")
    second = make_skill("two/same")
    text = f"""
[skillsets.g]
sources = ["{first.parent.as_posix()}", "{second.parent.as_posix()}"]

[skillsets.test]
include = ["g"]
"""
    path = write(tmp_path / "conf.toml", text)
    run_fail("check", "--config", str(path))
    captured = capsys.readouterr()
    assert "error: skill 'same' is provided by both" in captured.err
    assert "skillset g (from" in captured.out
    assert "2 source(s)" in captured.out


def test_check_prints_an_optional_source_as_skipped(tmp_path: Path, make_skill: WRITE, capsys: pytest.CaptureFixture[str]) -> None:
    root = make_skill("solo")
    text = f"""
[skillsets.g]
sources = ["{root.parent.as_posix()}", {{ path = "{(tmp_path / "absent").as_posix()}", optional = true }}]

[skillsets.test]
include = ["g"]
"""
    path = write(tmp_path / "conf.toml", text)
    run("check", "--config", str(path))
    err = capsys.readouterr().err
    assert "skipped optional" in err


def test_check_lists_each_ref_of_one_repository_under_its_own_name(tmp_path: Path, make_skill: WRITE, capsys: pytest.CaptureFixture[str]) -> None:
    """Two refs of one repository are two checkouts, and the listing tells them apart."""
    cache = tmp_path / "cache"
    path, first, second = two_refs(tmp_path)
    seed_checkout(cache, tmp_path, first, make_skill, "one")
    seed_checkout(cache, tmp_path, second, make_skill, "two")
    run("check", "--config", str(path), "--cache", str(cache))
    out = capsys.readouterr().out
    assert "  gh:acme/lib@v1: 1 skills" in out
    assert "  gh:acme/lib@v2: 1 skills" in out
    assert "skillset g — 2 skills" in out


def test_check_names_both_refs_when_they_provide_one_skill(tmp_path: Path, make_skill: WRITE, capsys: pytest.CaptureFixture[str]) -> None:
    """One skill from two refs is a real collision; the message says which two, not only how many."""
    cache = tmp_path / "cache"
    path, first, second = two_refs(tmp_path)
    for source in (first, second):
        seed_checkout(cache, tmp_path, source, make_skill, "same")
    run_fail("check", "--config", str(path), "--cache", str(cache))
    assert "error: skill 'same' is provided by both gh:acme/lib@v1 and gh:acme/lib@v2" in capsys.readouterr().err


def test_validate_accepts_a_clean_declaration(tmp_path: Path, skills_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write(tmp_path / "conf.toml", config_text(skills_root))
    run("validate", "--config", str(path))
    out = capsys.readouterr().out
    assert "1 skillset(s) from 1 file(s)" in out
    assert "skillset test — 3 skills" in out


def test_validate_refuses_a_source_outside_the_repository(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write(tmp_path / "conf.toml", '[skillsets.test]\nsources = ["/etc"]\n')
    run_fail("validate", "--config", str(path))
    assert "is outside" in capsys.readouterr().err


def test_validate_reports_a_source_that_does_not_exist(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write(tmp_path / "conf.toml", f'[skillsets.test]\nsources = ["{(tmp_path / "absent").as_posix()}"]\n')
    run_fail("validate", "--config", str(path))
    assert "does not exist" in capsys.readouterr().err


def test_validate_skips_a_git_source(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A git source needs a checkout, so it is reported as not checked — and the rest still is."""
    path = write(tmp_path / "conf.toml", '[skillsets.test]\nsources = ["gh:acme/lib/skills"]\n')
    run("validate", "--config", str(path))
    captured = capsys.readouterr()
    assert "not checked without a cache" in captured.err
    assert "not every source could be read" in captured.out


def test_validate_checks_one_skillset(tmp_path: Path, skills_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write(tmp_path / "conf.toml", multi_config(skills_root))
    run("validate", "--config", str(path), "--skillset", "small")
    out = capsys.readouterr().out
    assert "skillset small — 2 skills" in out
    assert "skillset large" not in out


def test_validate_rejects_an_unknown_skillset(tmp_path: Path, skills_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write(tmp_path / "conf.toml", multi_config(skills_root))
    run_fail("validate", "--config", str(path), "--skillset", "nope")
    assert "unknown skillset 'nope'" in capsys.readouterr().err


def multi_config(skills_root: Path) -> str:
    return f"""
[skillsets.shared]
sources = ["{(skills_root / "base").as_posix()}"]

[skillsets.alpha]
sources = ["{(skills_root / "alpha").as_posix()}"]

[skillsets.beta]
sources = ["{(skills_root / "beta").as_posix()}"]

[skillsets.small]
include = ["shared", "alpha"]

[skillsets.large]
include = ["shared", "alpha", "beta"]
"""


def test_validate_reports_a_skill_name_provided_twice(tmp_path: Path, make_skill: WRITE, capsys: pytest.CaptureFixture[str]) -> None:
    make_skill("one/same")
    text = """
[skillsets.first]
sources = ["./one"]

[skillsets.second]
sources = ["./one"]

[skillsets.both]
include = ["first", "second"]
"""
    path = write(tmp_path / "conf.toml", text)
    run_fail("validate", "--config", str(path))
    assert "provided twice" in capsys.readouterr().err


def test_validate_skillsets_is_the_same_command(tmp_path: Path, skills_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The command answers to the name the issue gives it, too."""
    path = write(tmp_path / "conf.toml", config_text(skills_root))
    run("validate-skillsets", "--config", str(path))
    assert "skillset test — 3 skills" in capsys.readouterr().out


def test_validate_refuses_an_unknown_key(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The schema of a table is the loader's business, and it refuses it before anything else."""
    path = write(tmp_path / "conf.toml", '[skillsets.test]\nsources = ["."]\ncolour = "red"\n')
    run_fail("validate", "--config", str(path))
    assert "unknown key(s): colour" in capsys.readouterr().err


def test_validate_refuses_an_unknown_include(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write(tmp_path / "conf.toml", '[skillsets.test]\ninclude = ["absent"]\n')
    run_fail("validate", "--config", str(path))
    assert "includes unknown skillset(s) absent" in capsys.readouterr().err


def test_validate_refuses_a_cycle(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write(tmp_path / "conf.toml", '[skillsets.first]\ninclude = ["second"]\n\n[skillsets.second]\ninclude = ["first"]\n')
    run_fail("validate", "--config", str(path))
    assert "form a cycle" in capsys.readouterr().err


def test_sync_reports_a_missing_configuration(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run_fail("sync", "--config", str(tmp_path / "absent.toml"))
    assert "error: config path does not exist" in capsys.readouterr().err


def test_sync_with_only_local_sources(tmp_path: Path, skills_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write(tmp_path / "conf.toml", config_text(skills_root))
    run("sync", "--config", str(path))
    assert "nothing to sync — only local sources" in capsys.readouterr().out


def test_sync_prints_the_resolved_commits(tmp_path: Path, skills_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    path = write(tmp_path / "conf.toml", config_text(skills_root))
    lock = tmp_path / "skills.lock.toml"

    def fake_sync(sources: Iterable[SkillSource], cache_root: Path, **_kwargs: object) -> SyncResult:
        assert list(sources)
        return SyncResult(
            commits={"owner/repo": "abcdef1234567890"},
            skipped=(("opt/repo", "is not synced"),),
            lock=lock,
        )

    monkeypatch.setattr(commands, "sync_sources", fake_sync)
    run("sync", "--config", str(path))
    captured = capsys.readouterr()
    assert "synced owner/repo at abcdef123456" in captured.out
    assert f"lock: {lock}" in captured.out
    assert "skipped optional opt/repo: is not synced" in captured.err


def test_sync_materialises_remote_declarations_and_nested_skillsets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cache = tmp_path / "cache"
    calls: list[str] = []

    def fake_materialise(source: SkillSource, target: Path) -> str:
        calls.append(source.locator)
        target.mkdir(parents=True, exist_ok=True)
        (target / ".git").mkdir(exist_ok=True)
        if source.locator == "gh:acme/lib":
            (target / "skillsets.toml").write_text(
                '[skillsets.top]\nsources = [{ path = "gh:acme/nested", kind = "skillsets" }]\n'
                '[skillsets.other]\nsources = [{ path = "gh:acme/nested", kind = "skillsets" }]\n',
                encoding="utf-8",
                newline="\n",
            )
        elif source.locator == "gh:acme/nested":
            (target / "skillsets.toml").write_text(
                '[skillsets.leaf]\nsources = ["gh:acme/leaf"]\n',
                encoding="utf-8",
                newline="\n",
            )
        return "abc123"

    def fake_sync(sources: Iterable[SkillSource], cache_root: Path, **_kwargs: object) -> SyncResult:
        assert cache_root == cache
        assert [source.locator for source in sources] == [
            "gh:acme/lib",
            "gh:acme/nested",
            "gh:acme/nested",
            "gh:acme/leaf",
        ]
        return SyncResult(commits={"gh:acme/lib": "abcdef123456"}, skipped=(), lock=None)

    monkeypatch.setattr(commands, "materialise", fake_materialise)
    monkeypatch.setattr(commands, "sync_sources", fake_sync)
    run("sync", "--config", "gh:acme/lib", "--cache", str(cache))
    captured = capsys.readouterr()
    assert "synced gh:acme/lib at abcdef123456" in captured.out
    assert calls == ["gh:acme/lib", "gh:acme/nested"]


def test_sync_skips_an_optional_skillset_source_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cache = tmp_path / "cache"
    local = write(
        tmp_path / "conf.toml",
        '[skillsets.top]\nsources = [{ path = "gh:acme/opt", kind = "skillsets", optional = true }]\n',
    )

    def fail(source: SkillSource, target: Path) -> str:
        raise SyncError("offline")

    monkeypatch.setattr(commands, "materialise", fail)
    monkeypatch.setattr(commands, "sync_sources", lambda sources, cache_root, **_kwargs: SyncResult(commits={}, skipped=(), lock=None))
    run("sync", "--config", str(local), "--cache", str(cache))
    assert "nothing to sync — only local sources" in capsys.readouterr().out


def test_sync_fails_for_a_strict_skillset_source_or_a_missing_declaration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cache = tmp_path / "cache"
    strict = write(
        tmp_path / "strict.toml",
        '[skillsets.top]\nsources = [{ path = "gh:acme/nope", kind = "skillsets" }]\n',
    )

    def fail(source: SkillSource, target: Path) -> str:
        raise SyncError("offline")

    monkeypatch.setattr(commands, "materialise", fail)
    run_fail("sync", "--config", str(strict), "--cache", str(cache))
    assert "error: offline" in capsys.readouterr().err
    empty = write(
        tmp_path / "empty.toml",
        '[skillsets.top]\nsources = [{ path = "./empty", kind = "skillsets" }]\n',
    )
    (tmp_path / "empty").mkdir()
    run_fail("sync", "--config", str(empty), "--cache", str(cache))
    assert "has no skillsets configuration" in capsys.readouterr().err
    optional = write(
        tmp_path / "optional.toml",
        '[skillsets.top]\nsources = [{ path = "./empty", kind = "skillsets", optional = true }]\n',
    )
    monkeypatch.setattr(commands, "sync_sources", lambda sources, cache_root, **_kwargs: SyncResult(commits={}, skipped=(), lock=None))
    run("sync", "--config", str(optional), "--cache", str(cache))
    assert "nothing to sync — only local sources" in capsys.readouterr().out


def test_sync_reports_a_failure(tmp_path: Path, skills_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    path = write(tmp_path / "conf.toml", config_text(skills_root))

    def fail(sources: Iterable[SkillSource], cache_root: Path, **_kwargs: object) -> SyncResult:
        raise SyncError("git is not installed")

    monkeypatch.setattr(commands, "sync_sources", fail)
    run_fail("sync", "--config", str(path))
    assert "error: git is not installed" in capsys.readouterr().err


def test_sync_reads_remote_declarations_and_nested_skillsets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    declarations = {
        "gh:acme/lib": (
            '[skillsets.top]\nsources = [{ path = "gh:acme/nested", kind = "skillsets" }]\n\n'
            '[skillsets.other]\nsources = [{ path = "gh:acme/nested", kind = "skillsets" }]\n'
        ),
        "gh:acme/nested": '[skillsets.leaf]\nsources = ["gh:acme/leaf/skills"]\n',
    }
    calls: list[str] = []

    def fake_materialise(source: SkillSource, target: Path) -> str:
        calls.append(source.locator)
        target.mkdir(parents=True, exist_ok=True)
        (target / ".git").mkdir(exist_ok=True)
        text = declarations.get(source.locator)
        if text is not None:
            (target / "skillsets.toml").write_text(text, encoding="utf-8", newline="\n")
        return "0" * 40

    seen: list[str] = []

    def fake_sync(sources: Iterable[SkillSource], cache_root: Path, **_kwargs: object) -> SyncResult:
        seen.extend(source.locator for source in sources)
        return SyncResult(commits={"gh:acme/lib": "a" * 40}, skipped=(), lock=None)

    monkeypatch.setattr(commands, "materialise", fake_materialise)
    monkeypatch.setattr(commands, "sync_sources", fake_sync)
    run("sync", "--config", "gh:acme/lib", "--cache", str(tmp_path / "cache"))
    assert calls == ["gh:acme/lib", "gh:acme/nested"]
    assert seen == ["gh:acme/lib", "gh:acme/nested", "gh:acme/nested", "gh:acme/leaf/skills"]
    assert "synced gh:acme/lib at aaaaaaaaaaaa" in capsys.readouterr().out


def test_sync_optional_remote_skillset_failure_is_skipped(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = write(
        tmp_path / "conf.toml",
        '[skillsets.top]\nsources = [{ path = "gh:acme/missing", kind = "skillsets", optional = true }]\n',
    )

    def fail(source: SkillSource, target: Path) -> str:
        raise SyncError("offline")

    monkeypatch.setattr(commands, "materialise", fail)
    monkeypatch.setattr(commands, "sync_sources", lambda sources, cache_root, **_kwargs: SyncResult(commits={}, skipped=(), lock=None))
    run("sync", "--config", str(path), "--cache", str(tmp_path / "cache"))
    assert "error:" not in capsys.readouterr().err


def test_sync_strict_remote_skillset_failure_is_reported(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = write(
        tmp_path / "conf.toml",
        '[skillsets.top]\nsources = [{ path = "gh:acme/missing", kind = "skillsets" }]\n',
    )

    def fail(source: SkillSource, target: Path) -> str:
        raise SyncError("offline")

    monkeypatch.setattr(commands, "materialise", fail)
    run_fail("sync", "--config", str(path), "--cache", str(tmp_path / "cache"))
    assert "error: offline" in capsys.readouterr().err


@pytest.mark.parametrize("optional", [False, True])
def test_sync_remote_skillset_without_declaration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    optional: bool,
) -> None:
    flag = ", optional = true" if optional else ""
    path = write(
        tmp_path / "conf.toml",
        f'[skillsets.top]\nsources = [{{ path = "gh:acme/empty", kind = "skillsets"{flag} }}]\n',
    )

    def empty(source: SkillSource, target: Path) -> str:
        target.mkdir(parents=True, exist_ok=True)
        (target / ".git").mkdir(exist_ok=True)
        return "0" * 40

    monkeypatch.setattr(commands, "materialise", empty)
    monkeypatch.setattr(commands, "sync_sources", lambda sources, cache_root, **_kwargs: SyncResult(commits={}, skipped=(), lock=None))
    if optional:
        run("sync", "--config", str(path), "--cache", str(tmp_path / "cache"))
        assert "error:" not in capsys.readouterr().err
    else:
        run_fail("sync", "--config", str(path), "--cache", str(tmp_path / "cache"))
        assert "has no skillsets configuration" in capsys.readouterr().err


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    run("--version")
    assert __version__ in capsys.readouterr().out


@pytest.mark.filterwarnings("ignore:Cyclopts application invoked without tokens")
def test_main(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["skillsets-mcp", "--version"])
    with pytest.raises(SystemExit) as info:
        main()
    assert info.value.code in (0, None)


@pytest.mark.filterwarnings("ignore:Cyclopts application invoked without tokens")
def test_module_entry_point(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["skillsets_mcp", "--version"])
    with pytest.raises(SystemExit) as info:
        runpy.run_module("skillsets_mcp", run_name="__main__")
    assert info.value.code in (0, None)


@pytest.fixture
def stub(monkeypatch: pytest.MonkeyPatch) -> Recorder:
    recorder = Recorder()
    monkeypatch.setattr(commands, "build_server", lambda *args, **kwargs: recorder)
    return recorder


def test_install_list(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    probe = fake_install_probe(tmp_path)
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None, fallback=False: probe)
    run("install", "--list", "acme/lib")
    out = capsys.readouterr().out
    assert "acme/lib — 3 skillset(s) from 1 file(s)" in out
    assert "alpha — Alpha Writer" in out


def test_install_writes_a_file_the_next_command_can_read(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The hints describe the file that was written, not the probe it came from.

    The write pins every source to a commit, so the written file's sources are git
    locators even when the probe read a checkout on disk. Hints computed from the probe
    would say "serve" for a catalogue that `sync` still has to fill.
    """
    probe = fake_install_probe(tmp_path)
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None, fallback=False: probe)
    target = tmp_path / "out" / "acme-lib.toml"
    run("install", "acme/lib", "--to", str(target))
    out = capsys.readouterr().out
    assert sorted(load_config([target]).skillsets) == ["acme-lib-all", "acme-lib-alpha", "acme-lib-beta"]
    assert "sync sources: skillsets-mcp sync --config" in out
    assert out.index("sync sources") < out.index("serve with")


def test_install_hints_a_discovered_target_without_config(monkeypatch: pytest.MonkeyPatch, fake_home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A file in the discovery directory needs no `--config` in the shell hint.

    The paste-ready fragment always names it: the client's environment is unknown.
    """
    monkeypatch.setenv("HOME", str(fake_home))
    probe = fake_install_probe(fake_home)
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None, fallback=False: probe)
    target = fake_home / ".config" / "skillsets" / "conf.d" / "acme-lib.toml"
    run("install", "acme/lib", "--to", str(target))
    out = capsys.readouterr().out
    assert "serve with: skillsets-mcp serve --skillset acme-lib-alpha\n" in out
    shell = out.split("serve with: ")[1].splitlines()[0]
    assert "--config" not in shell


def test_install_warns_about_a_skillset_sync_cannot_fix(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A duplicate skill name survives every `sync`, so the write must say so."""
    text = """\
[skillsets.one]
sources = ["./skills/one"]

[skillsets.two]
sources = ["./skills/two"]

[skillsets.all]
title = "Broken"
description = "Two skillsets provide the same skill."
include = ["one", "two"]
"""
    probe = fake_install_probe(tmp_path, config=text)
    for name in ("one", "two"):
        folder = probe.root / "skills" / name / "duplicate"
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text("---\nname: duplicate\ndescription: Same name.\n---\n", encoding="utf-8", newline="\n")
    # A repository without a remote keeps its sources as local paths, so the written
    # file resolves without `sync` and the duplicate becomes the only failure.
    local = dataclasses.replace(probe, url=None)
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None, fallback=False: local)
    target = tmp_path / "out" / "acme-lib.toml"
    run("install", "acme/lib", "--to", str(target))
    captured = capsys.readouterr()
    assert "warning:" in captured.err
    assert "'acme-lib-all' was installed but does not resolve" in captured.err
    assert "duplicate" in captured.err
    assert "sync sources" not in captured.out, "a duplicate is not a missing sync"


def test_install_says_when_it_repinned_an_existing_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A second install is the update command, so it reports the pins it moved."""
    text = """\
[skillsets.all]
sources = ["."]

[skillsets.alpha]
title = "Alpha Writer"
include = ["all"]

[skillsets.beta]
title = "Beta Writer"
include = ["all"]
"""
    target = tmp_path / "out" / "acme-lib.toml"
    first = fake_install_probe(tmp_path, config=text)
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None, fallback=False: first)
    run("install", "acme/lib", "--to", str(target))
    assert "re-pinned" not in capsys.readouterr().out
    moved = dataclasses.replace(first, commit="def456")
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None, fallback=False: moved)
    run("install", "acme/lib", "--to", str(target))
    out = capsys.readouterr().out
    assert "installed 3 skillset(s)" in out, "the pins changed, so the file changed"
    assert "re-pinned every source of those tables" in out
    assert "abc123" not in target.read_text(encoding="utf-8")
    assert "def456" in target.read_text(encoding="utf-8")


def test_install_prints_a_paste_ready_mcp_fragment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The proposal's last follow-up: the JSON a host actually pastes, not a shell line."""
    probe = fake_install_probe(tmp_path)
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None, fallback=False: probe)
    target = tmp_path / "out" / "acme-lib.toml"
    run("install", "acme/lib", "--to", str(target))
    out = capsys.readouterr().out
    payload = json.loads(out.split("paste into your MCP client: ")[1])
    assert payload == {
        "mcpServers": {
            "acme-lib-alpha": {
                "command": "uvx",
                "args": ["skillsets-mcp", "serve", "--skillset", "acme-lib-alpha", "--config", str(target)],
            },
            "acme-lib-beta": {
                "command": "uvx",
                "args": ["skillsets-mcp", "serve", "--skillset", "acme-lib-beta", "--config", str(target)],
            },
        }
    }


def test_install_fragment_omits_the_selector_for_one_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """With one root there is nothing to choose, so the fragment stays short."""
    text = """\
[skillsets.solo]
title = "Solo"
sources = ["."]
"""
    probe = fake_install_probe(tmp_path, config=text)
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None, fallback=False: probe)
    target = tmp_path / "out" / "acme-lib.toml"
    run("install", "acme/lib", "--to", str(target))
    out = capsys.readouterr().out
    payload = json.loads(out.split("paste into your MCP client: ")[1])
    assert list(payload["mcpServers"]) == ["acme-lib-solo"]
    args = payload["mcpServers"]["acme-lib-solo"]["args"]
    assert "--skillset" not in args
    assert args[-2:] == ["--config", str(target)]


def test_install_hints_sync_for_unresolved_sources(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A pinned git source was never read, so `sync` is a hint, not a warning."""
    probe = fake_install_probe(tmp_path)
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None, fallback=False: probe)
    monkeypatch.setenv("SKILLSETS_CACHE", str(tmp_path / "cache"))
    target = tmp_path / "out" / "acme-lib.toml"
    run("install", "acme/lib", "--to", str(target))
    captured = capsys.readouterr()
    assert "sync sources: skillsets-mcp sync --config" in captured.out
    assert captured.out.index("sync sources") < captured.out.index("serve with")
    assert "warning:" not in captured.err


def test_install_list_json(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    probe = fake_install_probe(tmp_path)
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None, fallback=False: probe)
    monkeypatch.setenv("SKILLSETS_CACHE", str(tmp_path / "cache"))
    run("install", "--list", "--json", "acme/lib")
    payload = json.loads(capsys.readouterr().out)
    assert payload["repository"] == "acme/lib"
    assert payload["declared"] == 3
    assert payload["config_files"] == [str(probe.config_files[0])]
    assert payload["skillsets"] == [
        {
            "name": "all",
            "title": "",
            "description": "",
            "skillsets": ["all"],
            "skills": None,
            "resolved": False,
            "error": UNSYNCED,
        },
        {
            "name": "alpha",
            "title": "Alpha Writer",
            "description": "",
            "skillsets": ["all", "alpha"],
            "skills": None,
            "resolved": False,
            "error": UNSYNCED,
        },
        {
            "name": "beta",
            "title": "Beta Writer",
            "description": "",
            "skillsets": ["all", "beta"],
            "skills": None,
            "resolved": False,
            "error": UNSYNCED,
        },
    ]


def test_install_list_json_counts_resolved_skills(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, skills_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    probe = fake_install_probe(tmp_path, skills_root=skills_root)
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None, fallback=False: probe)
    run("install", "--list", "--json", "acme/lib")
    payload = json.loads(capsys.readouterr().out)
    assert [row["skills"] for row in payload["skillsets"]] == [3, 3, 3]
    assert all(row["resolved"] for row in payload["skillsets"])


def test_install_json_needs_list(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None, fallback=False: fake_install_probe(Path("unused")))
    run_fail("install", "--json", "acme/lib")
    assert "--json only applies to --list" in capsys.readouterr().err


@pytest.mark.parametrize("flags", [("--list",), ("--list", "--json")])
def test_install_list_reports_an_uninstallable_repository_as_an_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], flags: tuple[str, ...]
) -> None:
    """Listing must fail the way `install` does, not advertise a repository it would refuse."""
    probe = fake_install_probe(tmp_path)
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None, fallback=False: probe)

    def refuse(*args: object, **kwargs: object) -> list[str]:
        raise ConfigError("source '../outside' is outside the repository")

    monkeypatch.setattr(commands.installer, "describe", refuse)
    monkeypatch.setattr(commands.installer, "installable", lambda found: refuse())
    run_fail("install", *flags, "acme/lib")
    captured = capsys.readouterr()
    assert "outside the repository" in captured.err
    assert "skillset(s) from" not in captured.out, "no header before the refusal"


def test_install_passes_the_namespace_through(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None, fallback=False: fake_install_probe(tmp_path))
    seen: dict[str, object] = {}
    real = installer.install

    def fake(repo: str, **options: Any) -> tuple[Path, tuple[str, ...], bool, bool]:
        seen.update(options)
        return real(repo, **options)

    monkeypatch.setattr(commands.installer, "install", fake)
    run("install", "acme/lib", "--namespace", "acme", "--to", str(tmp_path / "out" / "a.toml"))
    assert seen["namespace"] == "acme"
    out = capsys.readouterr().out
    assert "installed 3 skillset(s) from acme/lib" in out
    assert "  acme-alpha" in out


def test_install_without_a_namespace_passes_none(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None, fallback=False: fake_install_probe(tmp_path))
    seen: dict[str, object] = {}

    real = installer.install

    def fake(repo: str, **options: Any) -> tuple[Path, tuple[str, ...], bool, bool]:
        seen.update(options)
        return real(repo, **options)

    monkeypatch.setattr(commands.installer, "install", fake)
    run("install", "acme/lib", "--to", str(tmp_path / "out" / "a.toml"))
    assert seen["namespace"] is None, "without --namespace the CLI must leave install's default prefixing alone"
    capsys.readouterr()


def test_install_reports_an_invalid_namespace(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None, fallback=False: fake_install_probe(tmp_path))

    def broken(repo: str, **options: object) -> tuple[Path, tuple[str, ...], bool, bool]:
        raise CatalogError("invalid namespace 'not a name' — use a non-empty name of letters, digits, '.', '_' or '-'")

    monkeypatch.setattr(commands.installer, "install", broken)
    run_fail("install", "acme/lib", "--namespace", "not a name")
    assert "invalid namespace" in capsys.readouterr().err


def test_install_releases_a_temporary_probe(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    checkout = tmp_path / "clone"
    checkout.mkdir()
    probe = dataclasses.replace(fake_install_probe(tmp_path), temporary=checkout)
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None, fallback=False: probe)
    run("install", "acme/lib", "--to", str(tmp_path / "out" / "acme-lib.toml"))
    assert not checkout.exists()


def test_install_reports_a_probe_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(repo: str, ref: str | None = None, fallback: bool = False) -> installer.Probe:
        raise ConfigError("boom")

    monkeypatch.setattr(commands.installer, "probe", broken)
    run_fail("install", "acme/lib")


def test_install_reports_a_write_failure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None, fallback=False: fake_install_probe(tmp_path))

    def broken(repo: str, **options: object) -> tuple[Path, tuple[str, ...], bool, bool]:
        raise ConfigError("no space")

    monkeypatch.setattr(commands.installer, "install", broken)
    run_fail("install", "acme/lib")


def fake_install_probe(tmp_path: Path, *, skills_root: Path | None = None, config: str | None = None) -> installer.Probe:
    root = tmp_path / "repo"
    root.mkdir(exist_ok=True)
    sources = "https://github.com/acme/lib/skills"
    if skills_root is not None:
        # A real repository keeps its sources inside the checkout; copying keeps the
        # probe installable, which `--list` now verifies. The fixture's source root can be
        # `tmp_path` itself, where the probe's own `repo/` lives, so skip it.
        shutil.copytree(skills_root, root / "skills", dirs_exist_ok=True, ignore=shutil.ignore_patterns("repo"))
        sources = "skills"
    file = write(
        root / "skillsets.toml",
        config
        if config is not None
        else f"""
[skillsets.all]
sources = ["{sources}"]

[skillsets.alpha]
title = "Alpha Writer"
include = ["all"]

[skillsets.beta]
title = "Beta Writer"
include = ["all"]
""",
    )
    return installer.Probe(
        root=root,
        owner="acme",
        name="lib",
        url="https://github.com/acme/lib.git",
        commit="abc123",
        config_files=(file,),
        config=load_config([file]),
    )


def two_refs(tmp_path: Path) -> tuple[Path, GitSource, GitSource]:
    """Write a configuration that pins one repository to two refs; return it and the two sources."""
    path = write(tmp_path / "conf.toml", TWO_REFS)
    first, second = load_config([path]).skillsets["g"].sources
    assert isinstance(first, GitSource)
    assert isinstance(second, GitSource)
    return path, first, second


def seed_checkout(cache: Path, base: Path, source: GitSource, make_skill: WRITE, name: str) -> None:
    """Make ``source`` look synced, holding one skill called ``name``."""
    target = source_dir(cache, source)
    (target / ".git").mkdir(parents=True)
    make_skill((target / "skills" / name).relative_to(base).as_posix())


def test_manage_verbs_end_to_end(
    tmp_path: Path, make_skill: WRITE, fake_home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    make_skill("one")
    make_skill("two")
    monkeypatch.chdir(tmp_path)

    run("create-skillset", "base", "--source", "./one", "--title", "Base")
    out = capsys.readouterr().out
    assert "created skillset 'base' in" in out
    assert "serve it with: skillsets-mcp serve --skillset base" in out

    run("create-skillset", "demo", "--source", "./two", "--include", "base")
    capsys.readouterr()
    run("catalog", "--skillset", "demo")
    assert "skillset demo — 2 skills" in capsys.readouterr().out

    run("edit-skillset", "demo", "--description", "The demo skillset.")
    assert "updated skillset 'demo' in" in capsys.readouterr().out

    run("add-source", "demo", "gh:acme/lib/skills/x")
    capsys.readouterr()
    declared = tmp_path / "skillsets.local.toml"
    assert "gh:acme/lib/skills/x" in declared.read_text(encoding="utf-8")

    run("remove-source", "demo", "gh:acme/lib/skills/x")
    capsys.readouterr()
    run("remove-include", "demo", "base")
    capsys.readouterr()
    run("add-include", "demo", "base")
    capsys.readouterr()
    run_fail("delete-skillset", "base")
    assert "rolled back" in capsys.readouterr().err

    run("delete-skillset", "demo")
    capsys.readouterr()
    run("delete-skillset", "base")
    capsys.readouterr()
    assert not declared.exists()


def test_manage_create_renders_source_options(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(tmp_path)

    run(
        "create-skillset",
        "demo",
        "--source",
        "gh:acme/lib/skills/x",
        "--ref",
        "v1",
        "--optional",
        "--select",
        "x-*",
        "--exclude",
        "x-old",
    )
    capsys.readouterr()

    text = (tmp_path / "skillsets.local.toml").read_text(encoding="utf-8")
    assert 'ref = "v1"' in text
    assert "optional = true" in text
    assert '"x-*"' in text
    assert '"x-old"' in text


def test_manage_verbs_refuse(tmp_path: Path, make_skill: WRITE, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    make_skill("one")
    monkeypatch.chdir(tmp_path)

    run_fail("create-skillset", "demo")
    assert "needs 'sources', 'include', or both" in capsys.readouterr().err

    run("create-skillset", "demo", "--source", "./one")
    capsys.readouterr()
    run_fail("create-skillset", "demo", "--source", "./one")
    assert "already exists" in capsys.readouterr().err
    run_fail("remove-source", "demo", "./absent")
    assert "has no source" in capsys.readouterr().err
    run_fail("edit-skillset", "nope", "--title", "X")
    assert "is not defined in the project scope" in capsys.readouterr().err
    run_fail("delete-skillset", "nope")
    assert "is not defined in the project scope" in capsys.readouterr().err
    run_fail("add-source", "nope", "./one")
    assert "is not defined in the project scope" in capsys.readouterr().err
    run_fail("add-include", "demo", "nope")
    assert "cannot include unknown skillset" in capsys.readouterr().err
    run_fail("remove-include", "demo", "nope")
    assert "does not include" in capsys.readouterr().err


def test_manage_dry_run_previews_every_verb(tmp_path: Path, make_skill: WRITE, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    make_skill("one")
    make_skill("two")
    monkeypatch.chdir(tmp_path)
    run("create-skillset", "base", "--source", "./one")
    run("create-skillset", "other", "--source", "./two")
    run("create-skillset", "demo", "--source", "./two")
    run("add-include", "demo", "base")
    capsys.readouterr()
    declared = tmp_path / "skillsets.local.toml"
    before = declared.read_text(encoding="utf-8")

    cases = [
        (("create-skillset", "extra", "--source", "./two"), "would create skillset 'extra' in"),
        (("edit-skillset", "base", "--description", "Preview"), "would update skillset 'base' in"),
        (("delete-skillset", "demo"), "would delete skillset 'demo' from"),
        (("add-source", "base", "./two"), "would update skillset 'base' in"),
        (("remove-source", "demo", "./two"), "would update skillset 'demo' in"),
        (("add-include", "base", "other"), "would update skillset 'base' in"),
        (("remove-include", "demo", "base"), "would update skillset 'demo' in"),
    ]
    for tokens, expected in cases:
        run(*tokens, "--dry-run")
        out = capsys.readouterr()
        assert out.err == ""
        assert expected in out.out
        assert "--- " in out.out
        assert "+++ " in out.out
        assert "serve it with" not in out.out
        assert declared.read_text(encoding="utf-8") == before

    run("edit-skillset", "base", "--description", "", "--dry-run")
    out = capsys.readouterr()
    assert "would update skillset 'base' in" in out.out
    assert "--- " not in out.out
    assert declared.read_text(encoding="utf-8") == before


def test_json_outputs_for_read_only_commands(tmp_path: Path, make_skill: WRITE, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    make_skill("one", description="One skill.")
    config = write(
        tmp_path / "conf.toml",
        '[skillsets.test]\ntitle = "Test"\ndescription = "A test."\nsources = ["./one"]\n',
    )
    run("catalog", "--config", str(config), "--json")
    catalog = json.loads(capsys.readouterr().out)
    assert catalog["skillset"] == "test"
    assert catalog["title"] == "Test"
    assert catalog["description"] == "A test."
    assert [(skill["name"], skill["description"], skill["source"]) for skill in catalog["skills"]] == [("one", "One skill.", "./one")]

    run("check", "--config", str(config), "--json")
    checked = json.loads(capsys.readouterr().out)
    assert checked["ok"] is True
    assert checked["config_files"] == [str(config)]
    assert checked["shadowed"] == []
    assert checked["problems"] == []
    row = checked["skillsets"][0]
    assert row["name"] == "test"
    assert row["path"] == str(config)
    assert row["skills"] == ["one"]
    assert row["problems"] == []
    assert row["sources"] == [{"locator": "./one", "skills": ["one"], "skipped": None}]

    run("validate", "--config", str(config), "--json")
    validated = json.loads(capsys.readouterr().out)
    assert validated["ok"] is True
    assert validated["config_files"] == [str(config)]
    assert validated["shadowed"] == []
    assert validated["counts"] == {"test": 1}
    assert validated["partial"] == []
    assert validated["findings"] == []
    assert validated["skillsets"] == [
        {
            "name": "test",
            "path": str(config),
            "sources": [{"locator": "./one", "skills": ["one"], "skipped": None}],
        }
    ]

    run("sync", "--config", str(config), "--json")
    synced = json.loads(capsys.readouterr().out)
    assert synced == {"commits": {}, "skipped": [], "lock": None}

    monkeypatch.chdir(tmp_path)
    write(tmp_path / "skillsets.local.toml", '[skillsets.x]\nsources = ["./one"]\n')
    write(tmp_path / ".skillsets.toml", '[skillsets.x]\nsources = ["./one"]\n')
    run("check", "--json")
    shadowed = json.loads(capsys.readouterr().out)
    assert shadowed["ok"] is True
    assert shadowed["shadowed"] == [{"name": "x", "path": str(tmp_path / ".skillsets.toml")}]


def test_json_outputs_report_failures(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bad = write(tmp_path / "bad.toml", '[skillsets.x]\nsources = ["./missing"]\n')
    run_fail("check", "--config", str(bad), "--json")
    out = capsys.readouterr()
    assert out.err == ""
    checked = json.loads(out.out)
    assert checked["ok"] is False
    assert checked["problems"]
    assert checked["skillsets"][0]["problems"] == checked["problems"]

    with pytest.raises(SystemExit) as info:
        app(["validate", "--config", str(bad), "--json"])
    assert info.value.code == 1
    out = capsys.readouterr()
    assert out.err == ""
    validated = json.loads(out.out)
    assert validated["ok"] is False
    assert validated["findings"]


def test_serve_hands_the_server_a_manager_and_a_reload(
    tmp_path: Path, skills_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    captured: dict[str, object] = {}

    def fake_build_server(*args: object, **kwargs: object) -> Recorder:
        captured.update(kwargs)
        return Recorder()

    monkeypatch.setattr(commands, "build_server", fake_build_server)
    path = write(tmp_path / "conf.toml", config_text(skills_root))
    run("serve", "--config", str(path))
    capsys.readouterr()

    assert captured["manager"] is not None
    reload = captured["reload"]
    assert callable(reload)
    assert sorted(skill.name for skill in cast(Callable[[], Iterable[Any]], reload)()) == [
        "alpha-only",
        "beta-only",
        "shared",
    ]


def test_lock_option_requires_the_lock_file(tmp_path: Path, skills_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    conf = write(tmp_path / "conf.toml", config_text(skills_root))
    missing = tmp_path / "missing.lock.toml"
    run_fail("catalog", "--config", str(conf), "--cache", str(tmp_path / "cache"), "--lock", str(missing))
    assert f"lock file {missing} does not exist" in capsys.readouterr().err


def test_locked_resolution_refuses_a_missing_checkout(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    conf = write(tmp_path / "conf.toml", '[skillsets.test]\nsources = ["gh:acme/lib/skills"]\n')
    source = load_config([conf]).skillsets["test"].sources[0]
    assert isinstance(source, GitSource)
    cache = tmp_path / "cache"
    write_lock(cache, {source.locator: LockEntry(url=source.url, ref=source.ref or "", commit="a" * 40)})
    run_fail("catalog", "--config", str(conf), "--cache", str(cache), "--locked")
    assert "is locked to aaaaaaaaaaaa but not in the cache" in capsys.readouterr().err


def test_locked_optional_remote_skillset_is_skipped(tmp_path: Path, skills_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    conf = write(
        tmp_path / "conf.toml",
        f'[skillsets.test]\nsources = ["{skills_root.as_posix()}", {{ path = "gh:acme/lib", kind = "skillsets", optional = true }}]\n',
    )
    source = load_config([conf]).skillsets["test"].sources[1]
    assert isinstance(source, GitSource)
    cache = tmp_path / "cache"
    write_lock(cache, {source.locator: LockEntry(url=source.url, ref=source.ref or "", commit="a" * 40)})
    run("catalog", "--config", str(conf), "--cache", str(cache), "--locked")
    captured = capsys.readouterr()
    assert "skipped optional" in captured.err
    assert "3 skills" in captured.out


def run(*tokens: str) -> None:
    with pytest.raises(SystemExit) as info:
        app(list(tokens))
    assert info.value.code in (0, None)


def test_locked_remote_configuration_requires_a_lock_entry(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cache = tmp_path / "cache"
    write_lock(cache, {})
    run_fail("catalog", "--config", "gh:acme/lib", "--cache", str(cache), "--locked")
    assert "is not in the lock file" in capsys.readouterr().err


def test_sync_locked_requires_an_existing_lock(tmp_path: Path, skills_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    conf = write(tmp_path / "conf.toml", config_text(skills_root))
    cache = tmp_path / "cache"
    run_fail("sync", "--config", str(conf), "--cache", str(cache), "--locked")
    assert f"lock file {cache / 'skills.lock.toml'} does not exist" in capsys.readouterr().err


def config_text(skills_root: Path) -> str:
    return f"""
[skillsets.test]
sources = ["{skills_root.as_posix()}"]
title = "Test Writer"
description = "A test skillset."
"""


def test_sync_locked_with_remote_configuration_checks_the_lock(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cache = tmp_path / "cache"
    write_lock(cache, {})
    run_fail("sync", "--config", "gh:acme/lib", "--cache", str(cache), "--locked")
    assert "is not in the lock file" in capsys.readouterr().err


def run_fail(*tokens: str) -> None:
    with pytest.raises(SystemExit) as info:
        app(list(tokens))
    assert info.value.code == 1


def test_configuration_sources_handles_locked_and_frozen_nested_sources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    strict = write(tmp_path / "strict.toml", '[skillsets.top]\nsources = [{ path = "gh:acme/nested", kind = "skillsets" }]\n')
    optional = write(
        tmp_path / "optional.toml",
        '[skillsets.top]\nsources = [{ path = "gh:acme/nested", kind = "skillsets", optional = true }]\n',
    )
    loaded_optional = load_config([optional])
    source = loaded_optional.skillsets["top"].sources[0]
    assert isinstance(source, GitSource)
    cache = tmp_path / "cache"
    lock = write_lock(cache, {source.locator: LockEntry(url=source.url, ref=source.ref or "", commit="a" * 40)})

    collected = commands._configuration_sources(loaded_optional, cache, lock_path=lock, locked=True)
    assert [item.locator for item in collected] == [source.locator]

    loaded_strict = load_config([strict])
    with pytest.raises(SyncError, match="is locked to aaaaaaaaaaaa but not in the cache"):
        commands._configuration_sources(loaded_strict, cache, lock_path=lock, locked=True)

    monkeypatch.setattr(
        commands,
        "sync_sources",
        lambda sources, cache_root, **kwargs: SyncResult(commits={}, skipped=(), lock=lock),
    )
    collected = commands._configuration_sources(loaded_optional, cache, lock_path=lock, frozen=True)
    assert [item.locator for item in collected] == [source.locator]


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path
