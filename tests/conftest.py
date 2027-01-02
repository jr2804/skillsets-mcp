"""Fixtures and helpers for the skillsets-mcp test suite."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from skillsets_mcp import link as link_module

SKILL_TEXT = """\
---
name: {name}
description: {description}
---

# {name}

Body of {name}.
"""


class _OsWithName:
    """An ``os`` proxy overriding only ``name``; Python 3.14's pathlib reads ``os.name``."""

    def __init__(self, name: str) -> None:
        self.name = name

    def __getattr__(self, attribute: str) -> Any:
        return getattr(os, attribute)


@pytest.fixture
def make_config(tmp_path: Path) -> Callable[..., Path]:
    """Write a configuration file into a conf.d directory below `tmp_path`."""

    def make(text: str, name: str = "conf.toml") -> Path:
        directory = tmp_path / "conf.d"
        directory.mkdir(exist_ok=True)
        path = directory / name
        path.write_text(text, encoding="utf-8", newline="\n")
        return path

    return make


@pytest.fixture
def posix_link_mode(monkeypatch: pytest.MonkeyPatch, os_with_name: Callable[[str], Any]) -> None:
    """Force symlink mode for link tests on every platform.

    The default stays copy on Windows (see ``link._mode``); tests that exercise
    symlink behaviour opt in here. Creating symlinks on Windows requires the
    privileges available on CI runners, which other link tests already use.
    """
    monkeypatch.setattr(link_module, "os", os_with_name("posix"))


@pytest.fixture
def os_with_name() -> Callable[[str], Any]:
    """Build an ``os`` proxy with a chosen ``name`` for platform-branch tests."""
    return _OsWithName


@pytest.fixture
def fake_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point `Path.home()` at a temporary directory."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    return home


@pytest.fixture
def skills_root(make_skill: Callable[..., Path]) -> Path:
    """A source root with three skills and one non-skill folder."""
    make_skill("base/shared")
    make_skill("alpha/alpha-only", files={"references/procedures.md": "Procedure text.\n"})
    make_skill("beta/beta-only")
    (make_skill("base/shared").parent / "not-a-skill").mkdir()
    return make_skill("base/shared").parents[1]


@pytest.fixture
def make_skill(tmp_path: Path) -> Callable[..., Path]:
    """Write a valid skill folder below `tmp_path` and return its path."""

    def make(relative: str, description: str = "A test skill.", *, files: dict[str, str] | None = None) -> Path:
        folder = tmp_path / relative
        folder.mkdir(parents=True, exist_ok=True)
        name = folder.name
        (folder / "SKILL.md").write_text(SKILL_TEXT.format(name=name, description=description), encoding="utf-8", newline="\n")
        for extra_name, text in (files or {}).items():
            target = folder / extra_name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8", newline="\n")
        return folder

    return make
