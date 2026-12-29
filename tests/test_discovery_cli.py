"""CLI, manage API and install tests for Phase 5 discovery."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from dulwich import porcelain

from skillsets_mcp import discover, manage
from skillsets_mcp import install as installer
from skillsets_mcp.cache import LockState
from skillsets_mcp.cli import commands
from skillsets_mcp.cli.app import app
from skillsets_mcp.config import load_config
from skillsets_mcp.errors import ConfigError, SyncError
from skillsets_mcp.sources import LocalSource
from skillsets_mcp.trust import TrustPolicy

AUTHOR = b"Test <test@example.com>"


def test_discover_cli_text_and_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(tmp_path)
    repo = tmp_path / "repo"
    write_skill(repo / "skills" / "alpha", "Alpha description.")
    write_skill(repo / "extra" / "beta", "Beta description.")
    cache = tmp_path / "cache"

    run("discover", "./repo", "--cache", str(cache))
    out = capsys.readouterr().out
    assert "2 skill(s)" in out
    assert "alpha" in out
    assert "Beta description." in out

    run("discover", "./repo", "--all", "--json", "--cache", str(cache))
    payload = json.loads(capsys.readouterr().out)
    assert payload["kind"] == "skills"
    assert {item["name"] for item in payload["skills"]} == {"alpha", "beta"}
    assert {item["path"] for item in payload["skills"]} == {"skills/alpha", "extra/beta"}

    run("discover", "./missing", "--optional", "--cache", str(cache))
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "skipped ./missing:" in captured.err

    run("discover", "./missing", "--optional", "--json", "--cache", str(cache))
    payload = json.loads(capsys.readouterr().out)
    assert payload["root"] is None
    assert payload["skipped"][0]["locator"] == "./missing"


def test_discover_cli_skill_without_description(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(tmp_path)
    source = LocalSource(locator="fake", path=tmp_path)
    result = discover.Discovery(
        source=source,
        root=tmp_path,
        skills=(discover.DiscoveredSkill(name="alpha", description="", path="alpha"),),
    )
    monkeypatch.setattr(discover, "inspect_source", lambda *args, **kwargs: result)
    run("discover", "fake")
    assert "(no description)" in capsys.readouterr().out


def test_discover_cli_skillsets_json_and_text(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(tmp_path)
    config = tmp_path / "remote.toml"
    config.write_text(
        '[skillsets.base]\nsources = ["gh:acme/lib/skills/x"]\n\n'
        '[skillsets.demo]\ntitle = "Demo"\ndescription = "Demo description."\n'
        'include = ["base"]\nsources = ["gh:acme/lib/skills/y"]\n',
        encoding="utf-8",
        newline="\n",
    )
    cache = tmp_path / "cache"

    run("discover", str(config), "--kind", "skillsets", "--cache", str(cache))
    out = capsys.readouterr().out
    assert "2 skillset(s) from 1 file(s)" in out
    assert "base — base" in out
    assert "demo — Demo" in out
    assert "Demo description." in out
    assert "include: base" in out
    assert "skillsets: base, demo" in out

    run("discover", str(config), "--kind", "skillsets", "--json", "--cache", str(cache))
    payload = json.loads(capsys.readouterr().out)
    assert payload["kind"] == "skillsets"
    assert payload["config_files"] == [str(config)]
    demo = next(item for item in payload["skillsets"] if item["name"] == "demo")
    assert demo["include"] == ["base"]
    assert demo["skillsets"] == ["base", "demo"]


def test_discover_cli_all_refuses_skillsets_and_uses_config_backends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    repo = tmp_path / "repo"
    write_skill(repo / "skills" / "alpha")
    cache = tmp_path / "cache"
    config = tmp_path / "config.toml"
    config.write_text('[skillsets.demo]\nsources = ["./repo"]\n', encoding="utf-8", newline="\n")

    run("discover", "./repo", "--config", str(config), "--cache", str(cache))
    assert "alpha" in capsys.readouterr().out

    run_fail("discover", "./repo", "--kind", "skillsets", "--all", "--cache", str(cache))
    assert "--all only applies to skill sources" in capsys.readouterr().err

    run_fail("discover", "gh:acme/lib", "--trusted-only", "--offline", "--cache", str(cache))
    assert "is not trusted" in capsys.readouterr().err

    run_fail("discover", "./repo", "--config", "gh:acme/lib", "--trusted-only", "--offline", "--cache", str(cache))
    assert "is not trusted" in capsys.readouterr().err


def test_optional_config_handles_remote_entries(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    lock = LockState(entries={}, locked=False, path=tmp_path / "skills.lock.toml")
    trust = TrustPolicy(git=(), paths=(), path=None)
    with pytest.raises(ConfigError, match="is not trusted"):
        commands._optional_config(["gh:acme/lib"], cache, lock_state=lock, offline=True, trust=trust)
    with pytest.raises(SyncError, match="offline: cache is missing"):
        commands._optional_config(["gh:acme/lib"], cache, lock_state=lock, offline=True, trust=None)


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (["--optional"], "--all cannot be combined with --optional"),
        (["--kind", "skillsets"], "--all only applies to skill sources"),
        (["--omit", "x"], "--all cannot be combined with --omit"),
        (["--frontmatter", "x=y"], "--all cannot be combined with --omit"),
        (["--frontmatter-remove", "x"], "--all cannot be combined with --omit"),
        (["--patch", "p.diff"], "--all cannot be combined with --omit"),
    ],
)
def test_add_source_all_cli_refuses_incompatible_options(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    extra: list[str],
    message: str,
) -> None:
    monkeypatch.chdir(tmp_path)
    write_skill(tmp_path / "base")
    write_skill(tmp_path / "repo" / "skills" / "alpha")
    run("create-skillset", "demo", "--source", "./base")
    capsys.readouterr()
    run_fail("add-source", "demo", "./repo", "--all", *extra)
    assert message in capsys.readouterr().err


def test_add_source_all_cli_and_manage_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(tmp_path)
    write_skill(tmp_path / "base")
    write_skill(tmp_path / "repo" / "skills" / "alpha")
    write_skill(tmp_path / "repo" / "extra" / "beta")
    cache = tmp_path / "cache"
    run("create-skillset", "demo", "--source", "./base")
    capsys.readouterr()

    run("add-source", "demo", "./repo", "--all", "--cache", str(cache))
    capsys.readouterr()
    loaded = load_config([tmp_path / "skillsets.local.toml"])
    locators = [source.locator for source in loaded.skillsets["demo"].sources]
    assert "./base" in locators
    assert "./repo/extra/beta" in locators
    assert "./repo/skills/alpha" in locators

    run_fail("add-source", "demo", "./repo", "--all", "--cache", str(cache))
    assert "already has source" in capsys.readouterr().err

    manager = manage.Manager(tmp_path, tmp_path / "home")
    with pytest.raises(ConfigError, match="--all needs a repository path or locator string"):
        manager.add_source("demo", {"path": "./repo"}, all_=True)
    with pytest.raises(ConfigError, match="already has source"):
        manager.add_source("demo", "./repo", all_=True)


def test_install_fallback_synthesizes_a_skillset(tmp_path: Path) -> None:
    repo = tmp_path / "lib"
    commit = init_git(repo, ["skills/alpha", "skills/beta"])

    with pytest.raises(ConfigError, match="does not advertise a skillsets configuration"):
        installer.probe(str(repo))

    probe = installer.probe(str(repo), fallback=True)
    assert probe.config_files == ()
    assert sorted(probe.config.skillsets) == ["lib"]
    synthetic = probe.config.skillsets["lib"]
    assert synthetic.title == "lib"
    assert [source.locator for source in synthetic.sources] == ["skills/alpha", "skills/beta"]

    target = tmp_path / "out" / "lib.toml"
    written, names, changed, moved = installer.install(str(repo), to=target, fallback=True)
    assert written == target
    assert changed is True
    assert moved is False
    assert names == ("lib-lib",)
    loaded = load_config([target])
    assert list(loaded.skillsets) == ["lib-lib"]
    assert [source.locator for source in loaded.skillsets["lib-lib"].sources] == [
        (repo / "skills" / "alpha").as_posix(),
        (repo / "skills" / "beta").as_posix(),
    ]
    assert commit in target.read_text(encoding="utf-8") or "skills/alpha" in target.read_text(encoding="utf-8")

    same, _names, changed, _moved = installer.install(str(repo), to=target, fallback=True)
    assert same == target
    assert changed is False

    namespaced, names, changed, _moved = installer.install(str(repo), to=tmp_path / "ns.toml", fallback=True, namespace="ns")
    assert namespaced.is_file()
    assert changed is True
    assert names == ("ns-lib",)

    empty = tmp_path / "empty"
    init_git(empty, ["just-a-file.txt"])
    with pytest.raises(ConfigError, match="has no discoverable skills"):
        installer.probe(str(empty), fallback=True)


def test_install_fallback_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(tmp_path)
    repo = tmp_path / "lib"
    init_git(repo, ["skills/alpha"])
    target = tmp_path / "out" / "lib.toml"
    run("install", str(repo), "--fallback", "--to", str(target))
    out = capsys.readouterr().out
    assert "installed 1 skillset(s)" in out
    assert target.is_file()
    run_fail("install", str(repo), "--to", str(tmp_path / "other.toml"))
    assert "does not advertise a skillsets configuration" in capsys.readouterr().err


def init_git(root: Path, rels: list[str]) -> str:
    root.mkdir(parents=True, exist_ok=True)
    for rel in rels:
        if rel.endswith(".txt"):
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("plain\n", encoding="utf-8", newline="\n")
        else:
            write_skill(root / rel)
    repo = porcelain.init(str(root))
    paths = [path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file() and ".git" not in path.parts]
    if paths:
        porcelain.add(repo, paths=paths)
    return porcelain.commit(repo, message=b"init", author=AUTHOR, committer=AUTHOR).decode()


def write_skill(folder: Path, description: str = "A test skill.", name: str | None = None) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    skill_name = name or folder.name
    front = f"---\nname: {skill_name}\ndescription: {description}\n---\n\n# {skill_name}\n"
    (folder / "SKILL.md").write_text(front, encoding="utf-8", newline="\n")
    return folder


def run(*tokens: str) -> None:
    with pytest.raises(SystemExit) as info:
        app(list(tokens))
    assert info.value.code in (0, None)


def run_fail(*tokens: str) -> None:
    with pytest.raises(SystemExit) as info:
        app(list(tokens))
    assert info.value.code == 1
