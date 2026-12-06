"""The project keeps the copier-uv-plus conventions it was generated with."""

from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).parents[1]


def test_project_identity() -> None:
    project = pyproject()["project"]

    assert project["name"] == "skillsets-mcp"
    assert project["scripts"] == {"skillsets-mcp": "skillsets_mcp.cli.app:main"}
    assert project["requires-python"] == ">=3.14"
    assert project["dynamic"] == ["version"]


def test_coverage_gate() -> None:
    data = pyproject()
    addopts = data["tool"]["pytest"]["ini_options"]["addopts"]

    assert "--cov=skillsets_mcp" in addopts
    assert "--cov=config_hierarchy" not in addopts
    assert data["tool"]["coverage"]["run"]["source"] == ["skillsets_mcp"]
    assert data["tool"]["coverage"]["report"]["fail_under"] == 100


def test_config_hierarchy_is_an_external_dependency() -> None:
    data = pyproject()

    assert "config-hierarchy>=2026.12.4" in data["project"]["dependencies"]
    assert "uv" not in data["tool"]
    assert not (ROOT / "packages" / "config-hierarchy").exists()


def test_packaging_includes_the_package() -> None:
    wheel = pyproject()["tool"]["hatch"]["build"]["targets"]["wheel"]

    assert wheel["packages"] == ["src/skillsets_mcp"]


def pyproject() -> dict:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def test_mise_runs_the_suite() -> None:
    text = (ROOT / ".config" / "mise" / "conf.d" / "quality.toml").read_text(encoding="utf-8")

    assert "[tasks.test]" in text


def test_example_configuration_ships() -> None:
    for name in ("3gpp", "etsi", "itut"):
        assert (ROOT / "examples" / f"{name}.toml").is_file()
