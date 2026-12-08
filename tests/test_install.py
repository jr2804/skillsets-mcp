"""Tests for installing a configuration from a repository."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from skillsets_mcp import install as installer
from skillsets_mcp.config import load_config
from skillsets_mcp.errors import ConfigError

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")

CONFIG = """\
[groups.base]
sources = ["acme/lib/skills/base"]

[groups.layered]
groups = ["base"]
sources = ["https://gitlab.example/tools/skills"]

[skillsets.alpha]
title = "Alpha Writer"
description = "The alpha skillset."
groups = ["base"]

[skillsets.beta]
title = "Beta Writer"
groups = ["layered"]
"""


def git_repo(root: Path, *, remote: str | None = "https://github.com/acme/lib.git") -> Path:
    """Turn 'root' into a git repository with one commit."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "skills" / "alpha").mkdir(parents=True, exist_ok=True)
    (root / "skills" / "alpha" / "SKILL.md").write_text(
        "---\nname: alpha\ndescription: A test skill.\n---\n\n# alpha\n",
        encoding="utf-8",
        newline="\n",
    )
    (root / "skillsets.toml").write_text(CONFIG, encoding="utf-8", newline="\n")
    run(root, "init", "-q")
    run(root, "add", ".")
    run(root, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-q", "-m", "initial")
    if remote is not None:
        run(root, "remote", "add", "origin", remote)
    return root


def run(root: Path, *args: str) -> None:
    subprocess.run([shutil.which("git") or "git", "-C", str(root), *args], check=True, capture_output=True)


def probe_of(tmp_path: Path, text: str = CONFIG, *, url: str | None = "https://github.com/acme/lib.git") -> installer.Probe:
    """A probe around a written configuration, without touching git."""
    root = tmp_path / "repo"
    root.mkdir(exist_ok=True)
    file = root / "skillsets.toml"
    file.write_text(text, encoding="utf-8", newline="\n")
    return installer.Probe(
        root=root,
        owner="acme" if url else None,
        name="lib",
        url=url,
        commit="abc123",
        config_files=(file,),
        config=load_config([file]),
    )


def test_render_pins_repository_sources(tmp_path: Path) -> None:
    probe = probe_of(tmp_path)
    rendered = installer.render(probe, probe.config.skillsets, pin="commit")
    assert 'sources = ["acme/lib/skills/base@abc123"]' in rendered
    assert '[groups."acme-lib-base"]' in rendered


def test_render_rewrites_local_sources(tmp_path: Path) -> None:
    text = CONFIG.replace('"acme/lib/skills/base"', '"./skills/base"')
    probe = probe_of(tmp_path, text)
    (probe.root / "skills" / "base").mkdir(parents=True)
    rendered = installer.render(probe, probe.config.skillsets, pin="commit")
    assert 'sources = ["acme/lib/skills/base@abc123"]' in rendered


def test_render_rejects_local_sources_outside(tmp_path: Path) -> None:
    text = CONFIG.replace('"acme/lib/skills/base"', '"../outside"')
    probe = probe_of(tmp_path, text)
    with pytest.raises(ConfigError, match="outside the repository"):
        installer.render(probe, probe.config.skillsets, pin="commit")


def test_render_keeps_foreign_sources(tmp_path: Path) -> None:
    text = CONFIG.replace(
        '"https://gitlab.example/tools/skills"',
        '{ path = "https://gitlab.example/tools/skills", ref = "v1", optional = true }',
    )
    probe = probe_of(tmp_path, text)
    rendered = installer.render(probe, probe.config.skillsets, pin="commit")
    assert '{ path = "https://gitlab.example/tools/skills", ref = "v1", optional = true }' in rendered


def test_render_shares_children_once(tmp_path: Path) -> None:
    probe = probe_of(tmp_path)
    rendered = installer.render(probe, probe.config.skillsets, pin="commit")
    assert rendered.count('[groups."acme-lib-base"]') == 1
    assert 'groups = ["acme-lib-layered"]' in rendered


def test_render_omits_an_empty_description(tmp_path: Path) -> None:
    probe = probe_of(tmp_path)
    rendered = installer.render(probe, (probe.config.skillsets[1],), pin="commit")
    assert 'description = ""' not in rendered
    assert 'title = "Beta Writer"' in rendered


def test_pin_variants(tmp_path: Path) -> None:
    probe = probe_of(tmp_path)
    assert installer._pin(probe, pin="none", ref=None) is None
    assert installer._pin(probe, pin="tag", ref="v2") == "v2"
    assert installer._pin(probe, pin="commit", ref=None) == "abc123"
    with pytest.raises(ConfigError, match="unknown pin"):
        installer._pin(probe, pin="branch", ref=None)
    with pytest.raises(ConfigError, match="at a tag"):
        installer._pin(probe, pin="tag", ref=None)


def test_pin_reads_the_exact_tag(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    run(root, "tag", "v1")
    probe = installer.probe(str(root))
    assert installer._pin(probe, pin="tag", ref=None) == "v1"


def test_identity_and_names() -> None:
    assert installer._identity("https://github.com/acme/lib.git", Path("x")) == ("acme", "lib")
    assert installer._identity("repo", Path("fallback")) == (None, "repo")
    assert installer._same_repo("https://github.com/acme/lib.git/", "https://github.com/acme/lib")
    assert not installer._same_repo("https://github.com/acme/other", "https://github.com/acme/lib")


def test_file_and_target_names(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    probe = probe_of(tmp_path)
    probe = replace(probe, owner="acme labs", name="lib")
    assert installer._file_name(probe) == "acme-labs-lib.toml"
    assert installer._default_target(probe) == tmp_path / ".config" / "skillsets" / "conf.d" / "acme-labs-lib.toml"


def test_probe_local_repository(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    probe = installer.probe(str(root))
    assert (probe.owner, probe.name) == ("acme", "lib")
    assert probe.commit is not None
    assert probe.config_files == (root / "skillsets.toml",)


def test_probe_local_repository_without_a_remote(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo", remote=None)
    probe = installer.probe(str(root))
    assert probe.url is None
    assert probe.owner is None


def test_probe_reads_pyproject_paths(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    (root / "pyproject.toml").write_text(
        '[tool.skillsets]\nconfigs = ["skillsets.toml"]\n', encoding="utf-8", newline="\n"
    )
    assert installer.probe(str(root)).config_files == (root / "skillsets.toml",)


def test_probe_ignores_a_pyproject_without_the_table(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    (root / "pyproject.toml").write_text("[project]\nname = 'demo'\n", encoding="utf-8", newline="\n")
    assert installer.probe(str(root)).config_files == (root / "skillsets.toml",)


def test_probe_rejects_a_bad_pyproject_table(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    (root / "pyproject.toml").write_text("[tool.skillsets]\nconfigs = 'one.toml'\n", encoding="utf-8", newline="\n")
    with pytest.raises(ConfigError, match="list of paths"):
        installer.probe(str(root))


def test_probe_rejects_a_missing_pyproject_config(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    (root / "pyproject.toml").write_text(
        '[tool.skillsets]\nconfigs = ["missing.toml"]\n', encoding="utf-8", newline="\n"
    )
    with pytest.raises(ConfigError, match="missing file"):
        installer.probe(str(root))


def test_probe_rejects_broken_toml(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    (root / "pyproject.toml").write_text("[tool.skillsets\n", encoding="utf-8", newline="\n")
    with pytest.raises(ConfigError, match="pyproject.toml"):
        installer.probe(str(root))


def test_probe_needs_a_configuration(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    (root / "skillsets.toml").unlink()
    with pytest.raises(ConfigError, match="does not advertise"):
        installer.probe(str(root))


def test_probe_rejects_a_local_source(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="needs a repository"):
        installer.probe("./not-a-repository")


def test_probe_rejects_a_ref_twice(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="names a ref twice"):
        installer.probe("acme/lib@v1", ref="v2")


def test_probe_clones_a_git_url(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    probe = installer.probe(root.as_uri())
    assert probe.config_files[0].name == "skillsets.toml"
    assert probe.name == "repo"


def test_clone_reports_missing_git(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(*args: object, **kwargs: object) -> None:
        raise FileNotFoundError

    monkeypatch.setattr(installer.subprocess, "run", missing)
    with pytest.raises(ConfigError, match="git is not installed"):
        installer._clone("https://example.invalid/x/y.git", None)


def test_clone_failure(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="cannot clone"):
        installer._clone(str(tmp_path / "missing"), None)
    with pytest.raises(ConfigError, match="cannot clone"):
        installer._clone(str(tmp_path / "missing"), "main")


def test_git_is_optional(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(installer.shutil, "which", lambda name: None)
    assert installer._git(tmp_path, "rev-parse", "HEAD") is None


def test_install_writes_pins_and_is_idempotent(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    target = tmp_path / "installed.toml"
    written, names, changed = installer.install(str(root), to=target)
    assert (written, names, changed) == (target, ("alpha", "beta"), True)
    text = target.read_text(encoding="utf-8")
    assert f"acme/lib/skills/base@{installer.probe(str(root)).commit}" in text
    assert installer.install(str(root), to=target) == (target, ("alpha", "beta"), False)


def test_install_writes_into_a_directory(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    directory = tmp_path / "conf.d"
    directory.mkdir()
    written, _, _ = installer.install(str(root), to=directory)
    assert written == directory / "acme-lib.toml"


def test_install_selects_one_skillset(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    _, names, _ = installer.install(str(root), to=tmp_path / "x.toml", skillset="beta")
    assert names == ("beta",)


def test_install_refuses_a_foreign_file(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    target = tmp_path / "foreign.toml"
    target.write_text("# mine\n", encoding="utf-8", newline="\n")
    with pytest.raises(ConfigError, match="not installed by skillsets-mcp"):
        installer.install(str(root), to=target)
    _, _, changed = installer.install(str(root), to=target, force=True)
    assert changed


def test_install_uses_the_default_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    root = git_repo(tmp_path / "repo")
    written, _, _ = installer.install(str(root))
    assert written == tmp_path / ".config" / "skillsets" / "conf.d" / "acme-lib.toml"


def test_describe_counts_and_reports_unresolved(tmp_path: Path) -> None:
    probe = probe_of(tmp_path)
    lines = installer.describe(probe, cache_root=tmp_path / "cache")
    assert lines[0].startswith("alpha — Alpha Writer (unresolved")
    local = probe_of(tmp_path, CONFIG.replace('"acme/lib/skills/base"', '"skills"'))
    skill = local.root / "skills" / "alpha"
    skill.mkdir(parents=True, exist_ok=True)
    (skill / "SKILL.md").write_text(
        "---\nname: alpha\ndescription: A test skill.\n---\n\n# alpha\n", encoding="utf-8", newline="\n"
    )
    assert "1 skills" in installer.describe(local, cache_root=tmp_path / "cache")[0]
