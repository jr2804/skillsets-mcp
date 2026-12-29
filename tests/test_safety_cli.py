"""Tests for offline and trust enforcement in CLI commands."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from dulwich import porcelain

from skillsets_mcp import trust
from skillsets_mcp.cli import commands
from skillsets_mcp.cli.app import app
from skillsets_mcp.config import load_config
from skillsets_mcp.errors import SyncError


def test_trust_verbs_round_trip(tmp_path: Path, fake_home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = tmp_path / "shared"
    root.mkdir()
    run("trust-add", "acme/*")
    assert "trusted git pattern 'acme/*'" in capsys.readouterr().out
    run("trust-add", "acme/*")

    run("trust-add", str(root), "--path")
    assert "trusted path root" in capsys.readouterr().out
    run("trust-add", str(root), "--path")

    run("trust-list")
    out = capsys.readouterr().out
    assert "git  acme/*" in out
    assert f"path {root.resolve()}" in out

    run("trust-remove", "acme/*")
    assert "removed trusted git pattern 'acme/*'" in capsys.readouterr().out
    run("trust-remove", str(root), "--path")
    assert "removed trusted path root" in capsys.readouterr().out

    run("trust-list")
    assert "no trusted sources" in capsys.readouterr().out
    run_fail("trust-remove", "missing")
    assert "is not in" in capsys.readouterr().err


def test_trust_verbs_report_broken_trust_file(fake_home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write(trust.trust_path(), "version = 1\nunknown = true\n")
    run_fail("trust-add", "acme/*")
    assert "unknown key" in capsys.readouterr().err
    run_fail("trust-remove", "acme/*")
    assert "unknown key" in capsys.readouterr().err
    run_fail("trust-list")
    assert "unknown key" in capsys.readouterr().err
    assert path.exists()


def test_check_trusted_only_refuses_then_allows(tmp_path: Path, fake_home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "outside"
    make_skill(outside / "skills" / "one")
    conf = write(
        project / "conf.toml",
        '[skillsets.test]\nsources = ["../outside/skills/one"]\n',
    )
    run_fail("check", "--config", str(conf), "--trusted-only")
    assert "is not trusted" in capsys.readouterr().err

    run("trust-add", str(outside), "--path")
    capsys.readouterr()
    run("check", "--config", str(conf), "--trusted-only")
    out = capsys.readouterr().out
    assert "1 skillset(s)" in out
    assert "one" in out


def test_sync_trusted_only_checks_remote_entries(tmp_path: Path, fake_home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run_fail("sync", "--config", "gh:acme/lib", "--trusted-only")
    assert "trust-add gh:acme/lib" in capsys.readouterr().err


def test_sync_trusted_only_allows_local_config_sources(tmp_path: Path, fake_home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    project = tmp_path / "project"
    make_skill(project / "skills" / "one")
    conf = write(project / "conf.toml", '[skillsets.test]\nsources = ["./skills/one"]\n')
    run("sync", "--config", str(conf), "--trusted-only")
    assert "nothing to sync" in capsys.readouterr().out


def test_sync_offline_missing_and_optional(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    strict = write(tmp_path / "strict.toml", '[skillsets.test]\nsources = ["gh:acme/lib"]\n')
    cache = tmp_path / "cache"
    run_fail("sync", "--config", str(strict), "--cache", str(cache), "--offline")
    assert "offline: cache is missing" in capsys.readouterr().err

    optional = write(tmp_path / "optional.toml", '[skillsets.test]\nsources = [{ path = "gh:acme/lib", optional = true }]\n')
    run("sync", "--config", str(optional), "--cache", str(cache), "--offline")
    captured = capsys.readouterr()
    assert "skipped optional" in captured.err
    assert "nothing to sync" in captured.out


def test_configuration_sources_offline_remote_declarations(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    strict = load_config([write(tmp_path / "strict.toml", '[skillsets.top]\nsources = [{ path = "gh:acme/nested", kind = "skillsets" }]\n')])
    with pytest.raises(SyncError, match="offline: cache is missing"):
        commands._configuration_sources(strict, cache, offline=True)

    optional = load_config(
        [
            write(
                tmp_path / "optional.toml",
                '[skillsets.top]\nsources = [{ path = "gh:acme/nested", kind = "skillsets", optional = true }]\n',
            )
        ]
    )
    collected = commands._configuration_sources(optional, cache, offline=True)
    assert [source.locator for source in collected] == ["gh:acme/nested"]


def test_install_trusted_only_refuses_and_allows(tmp_path: Path, fake_home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = tmp_path / "repo"
    make_skill(repo / "skills" / "one")
    write(repo / "skillsets.toml", '[skillsets.one]\nsources = ["./skills/one"]\n')
    porcelain_repo = porcelain.init(str(repo))
    porcelain.add(porcelain_repo, paths=["skills/one/SKILL.md", "skillsets.toml"])
    porcelain.commit(
        porcelain_repo,
        message=b"init",
        author=b"Test <test@example.com>",
        committer=b"Test <test@example.com>",
    )
    porcelain_repo.close()

    run_fail("install", str(repo), "--trusted-only")
    assert "trust-add --path" in capsys.readouterr().err

    run_fail("install", "gh:acme/lib", "--trusted-only")
    assert "trust-add gh:acme/lib" in capsys.readouterr().err

    run_fail("install", "gh:acme/lib", "--offline")
    assert "offline: install cannot fetch" in capsys.readouterr().err

    run("trust-add", str(repo), "--path")
    capsys.readouterr()
    run("install", str(repo), "--trusted-only", "--list")
    assert "1 skillset(s)" in capsys.readouterr().out


def test_enforce_trust_tree_walks_remote_declarations(tmp_path: Path) -> None:
    project = tmp_path / "project"
    remote = project / "remote"
    make_skill(remote / "skills" / "nested")
    write(remote / "skillsets.toml", '[skillsets.nested]\nsources = ["./skills/nested"]\n')
    broken = project / "broken"
    write(broken / "skillsets.toml", "broken = [")
    empty = project / "empty"
    empty.mkdir(parents=True)

    conf = write(
        project / "conf.toml",
        "[skillsets.top]\nsources = ["
        '{ path = "./remote", kind = "skillsets" }, '
        '{ path = "./remote", kind = "skillsets" }, '
        '{ path = "./broken", kind = "skillsets" }, '
        '{ path = "./empty", kind = "skillsets" }'
        "]\n",
    )
    loaded = load_config([conf])
    policy = trust.TrustPolicy(git=(), paths=(str(project.resolve()),), path=trust.trust_path(tmp_path / "home"))
    commands._enforce_trust_tree(loaded, tmp_path / "cache", policy)


def test_serve_trusted_only_refuses_remote_config_and_untrusted_source(
    tmp_path: Path, fake_home: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    run_fail("serve", "--config", "gh:acme/lib", "--trusted-only")
    assert "trust-add gh:acme/lib" in capsys.readouterr().err

    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "outside"
    make_skill(outside / "one")
    conf = write(project / "conf.toml", '[skillsets.test]\nsources = ["../outside/one"]\n')
    run_fail("serve", "--config", str(conf), "--trusted-only")
    assert "is not trusted" in capsys.readouterr().err

    class Server:
        def run(self, **kwargs: Any) -> None:
            self.kwargs = kwargs

    server = Server()
    monkeypatch.setattr(commands, "build_server", lambda *a, **k: server)
    run("trust-add", str(outside), "--path")
    capsys.readouterr()
    run("serve", "--config", str(conf), "--trusted-only")
    assert server.kwargs == {"transport": "stdio"}


def run(*tokens: str) -> None:
    with pytest.raises(SystemExit) as info:
        app(list(tokens))
    assert info.value.code in (0, None)


def run_fail(*tokens: str) -> None:
    with pytest.raises(SystemExit) as info:
        app(list(tokens))
    assert info.value.code == 1


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def make_skill(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {folder.name}\ndescription: A test skill.\n---\n\n# {folder.name}\n",
        encoding="utf-8",
        newline="\n",
    )
    return folder
