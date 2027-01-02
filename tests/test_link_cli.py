"""Tests for the ``link`` CLI command."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from skillsets_mcp import link as link_module
from skillsets_mcp.cli.app import app


@pytest.mark.usefixtures("posix_link_mode")
def test_link_cli_outputs_linked_replaced_pruned_and_conflicts(
    tmp_path: Path,
    fake_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(fake_home))
    one = write_skill(tmp_path, "skills/one")
    write_skill(tmp_path, "skills/two")
    config = tmp_path / "skillsets.local.toml"
    config.write_text('[skillsets.demo]\nsources = ["./skills"]\n', encoding="utf-8", newline="\n")

    run("link", "--config", str(config))
    output = capsys.readouterr().out
    target = tmp_path / ".agents" / "skills"
    assert str(target.resolve()) in output
    assert "2 linked, 0 replaced, 0 unchanged, 0 pruned (symlink)" in output
    assert "  linked one" in output
    assert (target / "one").is_symlink()

    run("link", "--config", str(config), "--copy")
    output = capsys.readouterr().out
    assert "0 linked, 2 replaced, 0 unchanged, 0 pruned (copy)" in output
    assert "  replaced one" in output

    (one / "SKILL.md").write_text(
        "---\nname: one\ndescription: updated\n---\n# one\n",
        encoding="utf-8",
        newline="\n",
    )
    config.write_text('[skillsets.demo]\nsources = ["./skills/one"]\n', encoding="utf-8", newline="\n")
    run("link", "--config", str(config), "--copy", "--prune")
    output = capsys.readouterr().out
    assert "pruned two" in output
    assert "  replaced one" in output
    assert "  pruned two" in output

    (target / "one" / "SKILL.md").write_text("hand edit", encoding="utf-8")
    run("link", "--config", str(config), "--copy")
    captured = capsys.readouterr()
    assert "warning: skipped one: was modified since the last link" in captured.err

    with pytest.raises(SystemExit) as exc:
        app(["link", "--config", str(config), "--copy", "--strict"])
    assert exc.value.code == 1
    assert "refusing to link with conflicts" in capsys.readouterr().err

    with pytest.raises(SystemExit) as exc:
        app(["link", "--config", str(config), "--copy", "--symlink"])
    assert exc.value.code == 1
    assert "--copy and --symlink cannot be combined" in capsys.readouterr().err


@pytest.mark.usefixtures("posix_link_mode")
def test_link_cli_global_and_dir_flags(
    tmp_path: Path,
    fake_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(fake_home))
    write_skill(tmp_path, "skills/one")
    config = tmp_path / "skillsets.local.toml"
    config.write_text('[skillsets.demo]\nsources = ["./skills"]\n', encoding="utf-8", newline="\n")
    extra = tmp_path / "extra-target"

    run("link", "--config", str(config), "--dir", str(extra))
    output = capsys.readouterr().out
    assert str(extra.resolve()) in output
    manifest = json.loads((extra / link_module.MANIFEST).read_text(encoding="utf-8"))
    assert manifest["entries"]["one"]["mode"] == "symlink"

    run("link", "--config", str(config), "--global")
    output = capsys.readouterr().out
    global_target = fake_home / ".agents" / "skills"
    assert str(global_target.resolve()) in output
    assert (global_target / "one").is_symlink()


def run(*tokens: str) -> None:
    with pytest.raises(SystemExit) as exc:
        app(list(tokens))
    assert exc.value.code in (0, None)


def write_skill(root: Path, relative: str, body: str = "Body") -> Path:
    path = root / relative
    path.mkdir(parents=True, exist_ok=True)
    name = path.name
    (path / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {name} skill.\n---\n# {name}\n{body}\n",
        encoding="utf-8",
        newline="\n",
    )
    return path
