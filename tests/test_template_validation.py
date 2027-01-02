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

    assert "config-hierarchy>=2026.12.5" in data["project"]["dependencies"]
    assert "uv" not in data["tool"]
    assert not (ROOT / "packages").exists()


def test_packaging_includes_the_package() -> None:
    wheel = pyproject()["tool"]["hatch"]["build"]["targets"]["wheel"]

    assert wheel["packages"] == ["src/skillsets_mcp"]


def test_package_is_marked_as_typed() -> None:
    """PEP 561: without `py.typed` a fully annotated package is still untyped for consumers."""
    assert (ROOT / "src" / "skillsets_mcp" / "py.typed").is_file()


def test_sdist_ships_the_tracked_repository_only() -> None:
    """Machine-local caches must never reach a published source distribution.

    Hatchling's default sdist applies the root .gitignore but not the nested ones, so
    `.cache/.gitignore` (`*`), `.rumdl_cache` and `.beads` shipped as ~130 entries. The
    target is an allowlist, so what ships is a deliberate choice rather than whatever
    happens to sit in the working tree.
    """
    targets = pyproject()["tool"]["hatch"]["build"]["targets"]

    assert "sdist" in targets, "a default sdist ships ignored caches"
    assert "/src/skillsets_mcp" in targets["sdist"]["include"]


def pyproject() -> dict:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def test_mise_runs_the_suite() -> None:
    text = (ROOT / ".config" / "mise" / "conf.d" / "quality.toml").read_text(encoding="utf-8")

    assert "[tasks.test]" in text


def test_example_configuration_ships() -> None:
    for name in ("basic", "composed"):
        assert (ROOT / "examples" / f"{name}.toml").is_file()


def test_dev_features_use_toml_manifests_and_skillsets() -> None:
    """The template's 2027.01.3 convention replaced the CSV skills and feature lists."""
    config = ROOT / ".config"
    answers = (ROOT / ".copier-answers.yml").read_text(encoding="utf-8")

    assert not (config / "mise" / "data" / "skills.csv").exists()
    assert not (config / "mise" / "data" / "dev-features.csv").exists()
    assert "feature_groups: coding,docs,tracking" in answers
    for group in ("docs", "tracking"):
        assert (config / "mise" / "dev-features" / f"{group}.toml").is_file()
    for group, source in (
        ("coding", "gh:jr2804/python-skills"),
        ("docs", "gh:jr2804/documentation-skills"),
    ):
        path = config / "skillsets" / "conf.d" / f"{group}.toml"
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        assert data["skillsets"][group]["sources"] == [source]
    assert (config / "skillsets" / "conf.d" / "tracking.toml").is_file()
    tracking = tomllib.loads((config / "mise" / "dev-features" / "tracking.toml").read_text(encoding="utf-8"))
    assert "github:gastownhall/beads" in tracking["tools"]
