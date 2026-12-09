"""Tests for the command line interface."""

from __future__ import annotations

import dataclasses
import json
import runpy
import shutil
import sys
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import pytest

from skillsets_mcp import __version__
from skillsets_mcp import install as installer
from skillsets_mcp.cli import commands
from skillsets_mcp.cli.app import app, main
from skillsets_mcp.config import load_config
from skillsets_mcp.errors import CatalogError, ConfigError, SyncError
from skillsets_mcp.sources import SkillSource
from skillsets_mcp.sync import SyncResult

WRITE = Callable[..., Path]
#: What a git source that was never synced reports; `--list` shows the resolver's own words.
UNSYNCED = "source 'https://github.com/acme/lib/skills' is not synced — run skillsets-mcp sync"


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


def test_catalog_needs_a_choice_between_skillsets(tmp_path: Path, skills_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write(tmp_path / "conf.toml", multi_config(skills_root))
    run_fail("catalog", "--config", str(path))
    assert "several skillsets declared (large, small)" in capsys.readouterr().err


def multi_config(skills_root: Path) -> str:
    return f"""
[groups.shared]
sources = ["{(skills_root / "base").as_posix()}"]

[groups.alpha]
sources = ["{(skills_root / "alpha").as_posix()}"]

[groups.beta]
sources = ["{(skills_root / "beta").as_posix()}"]

[skillsets.small]
groups = ["shared", "alpha"]

[skillsets.large]
groups = ["shared", "alpha", "beta"]
"""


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


def test_serve_stdio(tmp_path: Path, skills_root: Path, stub: Recorder, capsys: pytest.CaptureFixture[str]) -> None:
    path = write(tmp_path / "conf.toml", config_text(skills_root))
    run("serve", "--config", str(path))
    assert stub.calls == [{"transport": "stdio"}]
    assert "serving 3 skills for skillset test over stdio" in capsys.readouterr().err


def test_serve_http(tmp_path: Path, skills_root: Path, stub: Recorder) -> None:
    path = write(tmp_path / "conf.toml", config_text(skills_root))
    run("serve", "--config", str(path), "--transport", "http", "--port", "9001")
    assert stub.calls == [{"transport": "http", "host": "127.0.0.1", "port": 9001}]


def test_serve_reports_an_optional_skip(tmp_path: Path, skills_root: Path, stub: Recorder, capsys: pytest.CaptureFixture[str]) -> None:
    extra = f'[groups.optional]\nsources = [{{ path = "{(tmp_path / "absent").as_posix()}", optional = true }}]\n'
    path = write(tmp_path / "conf.toml", config_text(skills_root, extra=extra))
    run("serve", "--config", str(path))
    assert stub.calls == [{"transport": "stdio"}]
    assert "skipped optional" in capsys.readouterr().err


def test_serve_rejects_a_broken_configuration(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write(tmp_path / "conf.toml", "nope = [")
    run_fail("serve", "--config", str(path))
    assert "error:" in capsys.readouterr().err


def test_check_counts(tmp_path: Path, skills_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write(tmp_path / "conf.toml", config_text(skills_root))
    run("check", "--config", str(path))
    out = capsys.readouterr().out
    assert "1 group(s), 1 skillset(s) from 1 file(s)" in out
    assert "skillset test (from" in out
    assert "group all — 3 skills from 1 source(s)" in out
    assert "shared" in out


def test_check_reports_overridden_skillsets(tmp_path: Path, skills_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    first = write(tmp_path / "a.toml", config_text(skills_root))
    second = write(tmp_path / "b.toml", '[skillset]\nname = "second"\n')
    run("check", "--config", str(first), "--config", str(second))
    out = capsys.readouterr().out
    assert "skillset test (from" in out
    assert "overridden skillset second (from" in out


def test_check_reports_duplicate_skills(tmp_path: Path, make_skill: WRITE, capsys: pytest.CaptureFixture[str]) -> None:
    first = make_skill("one/same")
    second = make_skill("two/same")
    text = f"""
[groups.g1]
sources = ["{first.parent.as_posix()}"]

[groups.g2]
sources = ["{second.parent.as_posix()}"]

[skillset]
name = "test"
groups = ["g1", "g2"]
"""
    path = write(tmp_path / "conf.toml", text)
    run_fail("check", "--config", str(path))
    err = capsys.readouterr().err
    assert "error: skill 'same' is provided by both" in err


def test_check_reports_an_empty_skillset(tmp_path: Path, make_skill: WRITE, capsys: pytest.CaptureFixture[str]) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    text = f"""
[groups.g]
sources = [{{ path = "{empty.as_posix()}", optional = true }}]

[skillset]
name = "test"
groups = ["g"]
"""
    path = write(tmp_path / "conf.toml", text)
    run_fail("check", "--config", str(path))
    err = capsys.readouterr().err
    assert "error: skillset 'test' resolved to 0 skills" in err


def test_check_reports_a_missing_configuration(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run_fail("check", "--config", str(tmp_path / "absent.toml"))
    assert "error: config path does not exist" in capsys.readouterr().err


def test_check_reports_a_failed_group(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    text = f"""
[groups.g]
sources = ["{(tmp_path / "absent").as_posix()}"]

[skillset]
name = "test"
groups = ["g"]
"""
    path = write(tmp_path / "conf.toml", text)
    run_fail("check", "--config", str(path))
    err = capsys.readouterr().err
    assert "error: source" in err
    assert "does not exist" in err
    assert "cannot be resolved: its group(s) g failed" in err


def test_check_accepts_a_composed_group(tmp_path: Path, make_skill: WRITE, capsys: pytest.CaptureFixture[str]) -> None:
    alpha = make_skill("one/alpha")
    beta = make_skill("two/beta")
    text = f"""
[groups.base]
sources = ["{alpha.parent.as_posix()}"]

[groups.top]
groups = ["base"]
sources = ["{beta.parent.as_posix()}"]

[skillset]
name = "test"
groups = ["top"]
"""
    path = write(tmp_path / "conf.toml", text)
    run("check", "--config", str(path))
    captured = capsys.readouterr()
    assert "skillset test — 2 skills" in captured.out
    assert "provided twice" not in captured.err


def test_check_prints_a_shared_failure_once(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    text = f"""
[groups.base]
sources = ["{(tmp_path / "absent").as_posix()}"]

[groups.top]
groups = ["base"]

[skillset]
name = "test"
groups = ["top"]
"""
    path = write(tmp_path / "conf.toml", text)
    run_fail("check", "--config", str(path))
    err = capsys.readouterr().err
    assert err.count("does not exist") == 1


def test_check_reports_a_duplicate_inside_a_group(tmp_path: Path, make_skill: WRITE, capsys: pytest.CaptureFixture[str]) -> None:
    first = make_skill("one/same")
    second = make_skill("two/same")
    text = f"""
[groups.g]
sources = ["{first.parent.as_posix()}", "{second.parent.as_posix()}"]

[skillset]
name = "test"
groups = ["g"]
"""
    path = write(tmp_path / "conf.toml", text)
    run_fail("check", "--config", str(path))
    captured = capsys.readouterr()
    assert "error: skill 'same' is provided by both" in captured.err
    assert "group g — 2 source(s)" in captured.out


def test_check_prints_an_optional_source_as_skipped(tmp_path: Path, make_skill: WRITE, capsys: pytest.CaptureFixture[str]) -> None:
    root = make_skill("solo")
    text = f"""
[groups.g]
sources = ["{root.parent.as_posix()}", {{ path = "{(tmp_path / "absent").as_posix()}", optional = true }}]

[skillset]
name = "test"
groups = ["g"]
"""
    path = write(tmp_path / "conf.toml", text)
    run("check", "--config", str(path))
    err = capsys.readouterr().err
    assert "skipped optional" in err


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

    def fake_sync(sources: Iterable[SkillSource], cache_root: Path) -> SyncResult:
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


def test_sync_reports_a_failure(tmp_path: Path, skills_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    path = write(tmp_path / "conf.toml", config_text(skills_root))

    def fail(sources: Iterable[SkillSource], cache_root: Path) -> SyncResult:
        raise SyncError("git is not installed")

    monkeypatch.setattr(commands, "sync_sources", fail)
    run_fail("sync", "--config", str(path))
    assert "error: git is not installed" in capsys.readouterr().err


def config_text(skills_root: Path, *, extra: str = "") -> str:
    return f"""
[groups.all]
sources = ["{skills_root.as_posix()}"]

[skillset]
name = "test"
title = "Test Writer"
description = "A test skillset."
{extra}
"""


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
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None: probe)
    run("install", "--list", "acme/lib")
    out = capsys.readouterr().out
    assert "acme/lib — 2 skillset(s) from 1 file(s)" in out
    assert "alpha — Alpha Writer" in out


def test_install_writes_a_file_the_next_command_can_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The hints describe the file that was written, not the probe it came from.

    The write pins every source to a commit, so the written file's sources are git
    locators even when the probe read a checkout on disk. Hints computed from the probe
    would say "serve" for a catalogue that `sync` still has to fill.
    """
    probe = fake_install_probe(tmp_path)
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None: probe)
    target = tmp_path / "out" / "acme-lib.toml"
    run("install", "acme/lib", "--to", str(target))
    out = capsys.readouterr().out
    assert [item.name for item in load_config([target]).skillsets] == ["alpha", "beta"]
    assert "sync sources: skillsets-mcp sync --config" in out
    assert out.index("sync sources") < out.index("serve with")


def test_install_hints_a_discovered_target_without_config(
    monkeypatch: pytest.MonkeyPatch, fake_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A file in the discovery directory needs no `--config` in the shell hint.

    The paste-ready fragment always names it: the client's environment is unknown.
    """
    monkeypatch.setenv("HOME", str(fake_home))
    probe = fake_install_probe(fake_home)
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None: probe)
    target = fake_home / ".config" / "skillsets" / "conf.d" / "acme-lib.toml"
    run("install", "acme/lib", "--to", str(target))
    out = capsys.readouterr().out
    assert "serve with: skillsets-mcp serve --skillset alpha\n" in out
    shell = out.split("serve with: ")[1].splitlines()[0]
    assert "--config" not in shell


def test_install_warns_about_a_skillset_sync_cannot_fix(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A duplicate skill name survives every `sync`, so the write must say so."""
    text = """\
[groups.one]
sources = ["./skills/one"]

[groups.two]
sources = ["./skills/two"]

[skillset]
name = "all"
title = "Broken"
description = "Two groups provide the same skill."
groups = ["one", "two"]
"""
    probe = fake_install_probe(tmp_path, config=text)
    for name in ("one", "two"):
        folder = probe.root / "skills" / name / "duplicate"
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text("---\nname: duplicate\ndescription: Same name.\n---\n", encoding="utf-8", newline="\n")
    # A repository without a remote keeps its sources as local paths, so the written
    # file resolves without `sync` and the duplicate becomes the only failure.
    local = dataclasses.replace(probe, url=None)
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None: local)
    target = tmp_path / "out" / "acme-lib.toml"
    run("install", "acme/lib", "--to", str(target))
    captured = capsys.readouterr()
    assert "warning:" in captured.err
    assert "'all' was installed but does not resolve" in captured.err
    assert "duplicate" in captured.err
    assert "sync sources" not in captured.out, "a duplicate is not a missing sync"


def test_install_says_when_it_repinned_an_existing_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A second install is the update command, so it reports the pins it moved."""
    text = """\
[groups.all]
sources = ["."]

[skillsets.alpha]
title = "Alpha Writer"
groups = ["all"]

[skillsets.beta]
title = "Beta Writer"
groups = ["all"]
"""
    target = tmp_path / "out" / "acme-lib.toml"
    first = fake_install_probe(tmp_path, config=text)
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None: first)
    run("install", "acme/lib", "--to", str(target))
    assert "re-pinned" not in capsys.readouterr().out
    moved = dataclasses.replace(first, commit="def456")
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None: moved)
    run("install", "acme/lib", "--to", str(target))
    out = capsys.readouterr().out
    assert "installed 2 skillset(s)" in out, "the pins changed, so the file changed"
    assert "re-pinned every source of those tables" in out
    assert "abc123" not in target.read_text(encoding="utf-8")
    assert "def456" in target.read_text(encoding="utf-8")


def test_install_prints_a_paste_ready_mcp_fragment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The proposal's last follow-up: the JSON a host actually pastes, not a shell line."""
    probe = fake_install_probe(tmp_path)
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None: probe)
    target = tmp_path / "out" / "acme-lib.toml"
    run("install", "acme/lib", "--to", str(target))
    out = capsys.readouterr().out
    payload = json.loads(out.split("paste into your MCP client: ")[1])
    assert payload == {
        "mcpServers": {
            "acme-lib-alpha": {
                "command": "uvx",
                "args": ["skillsets-mcp", "serve", "--skillset", "alpha", "--config", str(target)],
            },
            "acme-lib-beta": {
                "command": "uvx",
                "args": ["skillsets-mcp", "serve", "--skillset", "beta", "--config", str(target)],
            },
        }
    }


def test_install_fragment_omits_the_selector_for_one_skillset(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """With one skillset there is nothing to choose, so the fragment stays short."""
    text = """\
[groups.all]
sources = ["."]

[skillset]
name = "solo"
title = "Solo"
groups = ["all"]
"""
    probe = fake_install_probe(tmp_path, config=text)
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None: probe)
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
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None: probe)
    monkeypatch.setenv("SKILLSETS_CACHE", str(tmp_path / "cache"))
    target = tmp_path / "out" / "acme-lib.toml"
    run("install", "acme/lib", "--to", str(target))
    captured = capsys.readouterr()
    assert "sync sources: skillsets-mcp sync --config" in captured.out
    assert captured.out.index("sync sources") < captured.out.index("serve with")
    assert "warning:" not in captured.err


def test_install_list_json(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    probe = fake_install_probe(tmp_path)
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None: probe)
    monkeypatch.setenv("SKILLSETS_CACHE", str(tmp_path / "cache"))
    run("install", "--list", "--json", "acme/lib")
    payload = json.loads(capsys.readouterr().out)
    assert payload["repository"] == "acme/lib"
    assert payload["declared"] == 2
    assert payload["config_files"] == [str(probe.config_files[0])]
    assert payload["skillsets"] == [
        {
            "name": "alpha",
            "title": "Alpha Writer",
            "description": "",
            "groups": ["all"],
            "skills": None,
            "resolved": False,
            "error": UNSYNCED,
        },
        {
            "name": "beta",
            "title": "Beta Writer",
            "description": "",
            "groups": ["all"],
            "skills": None,
            "resolved": False,
            "error": UNSYNCED,
        },
    ]


def test_install_list_json_counts_resolved_skills(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, skills_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    probe = fake_install_probe(tmp_path, skills_root=skills_root)
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None: probe)
    run("install", "--list", "--json", "acme/lib")
    payload = json.loads(capsys.readouterr().out)
    assert [row["skills"] for row in payload["skillsets"]] == [3, 3]
    assert all(row["resolved"] for row in payload["skillsets"])


def test_install_json_needs_list(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None: fake_install_probe(Path("unused")))
    run_fail("install", "--json", "acme/lib")
    assert "--json only applies to --list" in capsys.readouterr().err


@pytest.mark.parametrize("flags", [("--list",), ("--list", "--json")])
def test_install_list_reports_an_uninstallable_repository_as_an_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], flags: tuple[str, ...]
) -> None:
    """Listing must fail the way `install` does, not advertise a repository it would refuse."""
    probe = fake_install_probe(tmp_path)
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None: probe)

    def refuse(*args: object, **kwargs: object) -> list[str]:
        raise ConfigError("source '../outside' is outside the repository")

    monkeypatch.setattr(commands.installer, "describe", refuse)
    monkeypatch.setattr(commands.installer, "installable", lambda found: refuse())
    run_fail("install", *flags, "acme/lib")
    captured = capsys.readouterr()
    assert "outside the repository" in captured.err
    assert "skillset(s) from" not in captured.out, "no header before the refusal"


def test_install_passes_the_namespace_through(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None: fake_install_probe(tmp_path))
    seen: dict[str, object] = {}
    real = installer.install

    def fake(repo: str, **options: Any) -> tuple[Path, tuple[str, ...], bool, bool]:
        seen.update(options)
        return real(repo, **options)

    monkeypatch.setattr(commands.installer, "install", fake)
    run("install", "acme/lib", "--namespace", "acme", "--to", str(tmp_path / "out" / "a.toml"))
    assert seen["namespace"] == "acme"
    out = capsys.readouterr().out
    assert "installed 2 skillset(s) from acme/lib" in out
    assert "  acme-alpha" in out


def test_install_without_a_namespace_passes_none(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None: fake_install_probe(tmp_path))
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
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None: fake_install_probe(tmp_path))

    def broken(repo: str, **options: object) -> tuple[Path, tuple[str, ...], bool, bool]:
        raise CatalogError("invalid namespace 'not a name' — use a non-empty name of letters, digits, '.', '_' or '-'")

    monkeypatch.setattr(commands.installer, "install", broken)
    run_fail("install", "acme/lib", "--namespace", "not a name")
    assert "invalid namespace" in capsys.readouterr().err


def test_install_refuses_a_dropped_singular_skillset(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    probe = fake_install_probe(tmp_path)
    first = write(
        tmp_path / "repo" / "skillsets" / "one.toml",
        '[groups.all]\nsources = ["https://github.com/acme/lib/skills"]\n\n[skillset]\nname = "one"\ntitle = "One"\ndescription = "d"\ngroups = ["all"]\n',
    )
    second = write(
        tmp_path / "repo" / "skillsets" / "two.toml",
        '[skillset]\nname = "two"\ntitle = "Two"\ndescription = "d"\ngroups = ["all"]\n',
    )
    loaded = load_config((first, second))
    assert [item.name for item in loaded.skillsets] == ["one"], "config.py keeps only the closest singular table"
    assert [item.name for item in loaded.overridden] == ["two"]
    shadowed = dataclasses.replace(probe, config=loaded, config_files=(first, second))
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None: shadowed)
    run_fail("install", "--list", "acme/lib")
    err = capsys.readouterr().err
    # The message lists the declaring files in discovery order, so assert membership
    # rather than one specific ordering.
    assert "all declare a singular [skillset]" in err
    assert str(first) in err
    assert str(second) in err
    assert "[skillsets.<name>]" in err


def test_install_releases_a_temporary_probe(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    checkout = tmp_path / "clone"
    checkout.mkdir()
    probe = dataclasses.replace(fake_install_probe(tmp_path), temporary=checkout)
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None: probe)
    run("install", "acme/lib", "--to", str(tmp_path / "out" / "acme-lib.toml"))
    assert not checkout.exists()


def run(*tokens: str) -> None:
    with pytest.raises(SystemExit) as info:
        app(list(tokens))
    assert info.value.code in (0, None)


def test_install_reports_a_probe_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(repo: str, ref: str | None = None) -> installer.Probe:
        raise ConfigError("boom")

    monkeypatch.setattr(commands.installer, "probe", broken)
    run_fail("install", "acme/lib")


def test_install_reports_a_write_failure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(commands.installer, "probe", lambda repo, ref=None: fake_install_probe(tmp_path))

    def broken(repo: str, **options: object) -> tuple[Path, tuple[str, ...], bool, bool]:
        raise ConfigError("no space")

    monkeypatch.setattr(commands.installer, "install", broken)
    run_fail("install", "acme/lib")


def run_fail(*tokens: str) -> None:
    with pytest.raises(SystemExit) as info:
        app(list(tokens))
    assert info.value.code == 1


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
[groups.all]
sources = ["{sources}"]

[skillsets.alpha]
title = "Alpha Writer"
groups = ["all"]

[skillsets.beta]
title = "Beta Writer"
groups = ["all"]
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


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path
