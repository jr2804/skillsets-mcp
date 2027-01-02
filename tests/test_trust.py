"""Tests for the user-layer trust policy."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from skillsets_mcp import trust
from skillsets_mcp.errors import ConfigError
from skillsets_mcp.sources import GitSource, LocalSource


def test_is_trusted_only_from_flag_and_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(trust.TRUSTED_ONLY_ENV, raising=False)
    assert not trust.is_trusted_only()
    assert not trust.is_trusted_only(False)
    for value in ("", "0", "false", "no", "off", " FALSE "):
        monkeypatch.setenv(trust.TRUSTED_ONLY_ENV, value)
        assert not trust.is_trusted_only()
    for value in ("1", "yes", "true"):
        monkeypatch.setenv(trust.TRUSTED_ONLY_ENV, value)
        assert trust.is_trusted_only()
    assert trust.is_trusted_only(True)


def test_trust_path_uses_the_user_layer(fake_home: Path) -> None:
    assert trust.trust_path() == fake_home / ".config" / "skillsets" / "trust.toml"
    assert trust.trust_path(fake_home / "other") == fake_home / "other" / ".config" / "skillsets" / "trust.toml"


def test_read_missing_and_valid_trust_list(fake_home: Path, tmp_path: Path) -> None:
    policy = trust.read_trust()
    assert policy.git == ()
    assert policy.paths == ()
    assert policy.path == trust.trust_path()

    path = trust.trust_path()
    path.parent.mkdir(parents=True)
    shared = str(tmp_path / "shared")
    path.write_text(f'version = 1\ngit = ["acme/*"]\npaths = [{json.dumps(shared)}]\n', encoding="utf-8")
    loaded = trust.read_trust()
    assert loaded.git == ("acme/*",)
    assert loaded.paths == (shared,)


@pytest.mark.parametrize(
    ("text", "match"),
    [
        ("version = 1\nunknown = 1\n", "unknown key"),
        ("git = []\n", "unsupported trust version"),
        ('version = 1\ngit = "acme/*"\n', "must be a list of non-empty strings"),
        ("version = 1\npaths = [1]\n", "must be a list of non-empty strings"),
        ('version = 1\ngit = [""]\n', "must be a list of non-empty strings"),
        ("version = ", "Invalid value"),
    ],
)
def test_read_rejects_malformed_trust_files(fake_home: Path, text: str, match: str) -> None:
    path = trust.trust_path()
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match=match):
        trust.read_trust()


def test_read_reports_os_errors(fake_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = trust.trust_path()
    path.parent.mkdir(parents=True)
    path.write_text("version = 1\n", encoding="utf-8")
    original = Path.read_text

    def fail(self: Path, encoding: str | None = None, errors: str | None = None, newline: str | None = None) -> str:
        if self == path:
            raise PermissionError("denied")
        return original(self, encoding=encoding, errors=errors, newline=newline)

    monkeypatch.setattr(Path, "read_text", fail)
    with pytest.raises(ConfigError, match="cannot read"):
        trust.read_trust()


def test_read_rejects_non_mapping(monkeypatch: pytest.MonkeyPatch, fake_home: Path) -> None:
    path = trust.trust_path()
    path.parent.mkdir(parents=True)
    path.write_text("version = 1\n", encoding="utf-8")
    monkeypatch.setattr(trust.tomllib, "loads", lambda text: [])
    with pytest.raises(ConfigError, match="invalid trust file"):
        trust.read_trust()


def test_write_trust_without_policy_path(fake_home: Path) -> None:
    path = trust.write_trust(trust.TrustPolicy(git=("acme/*",), paths=()))
    assert path == trust.trust_path()
    assert path.read_text(encoding="utf-8") == 'version = 1\ngit = ["acme/*"]\npaths = []\n'


def test_add_and_remove_git_patterns(fake_home: Path) -> None:
    updated = trust.add_trust("acme/*")
    assert updated.git == ("acme/*",)
    assert trust.add_trust("acme/*").git == ("acme/*",)
    assert trust.read_trust().git == ("acme/*",)
    removed = trust.remove_trust("acme/*")
    assert removed.git == ()
    with pytest.raises(ConfigError, match="is not in"):
        trust.remove_trust("acme/*")


def test_add_and_remove_path_roots(fake_home: Path, tmp_path: Path) -> None:
    root = tmp_path / "shared"
    root.mkdir()
    updated = trust.add_trust(str(root), path=True)
    assert updated.paths == (str(root.resolve()),)
    assert trust.add_trust(str(root), path=True).paths == (str(root.resolve()),)
    removed = trust.remove_trust(str(root), path=True)
    assert removed.paths == ()
    with pytest.raises(ConfigError, match="is not in"):
        trust.remove_trust(str(root), path=True)


def test_allowed_roots_dedups_files_and_repo_roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = tmp_path / "project"
    project.mkdir()
    conf = project / "conf.d" / "one.toml"
    conf.parent.mkdir()
    conf.write_text("", encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()

    def fake_repo_root(path: Path) -> Path | None:
        return repo if path == conf.parent else None

    monkeypatch.setattr(trust.git, "repo_root", fake_repo_root)
    roots = trust.allowed_roots([conf, conf], cwd=project)
    assert roots == (project.resolve(), (conf.parent).resolve(), repo.resolve())


def test_require_source_allows_git_by_locator_or_url() -> None:
    source = GitSource(locator="gh:acme/lib", url="https://github.com/acme/lib.git")
    trust.require_source(source, policy=trust.TrustPolicy(git=("gh:acme/*",)))
    trust.require_source(source, policy=trust.TrustPolicy(git=("https://github.com/acme/*",)))
    with pytest.raises(ConfigError, match="trust-add gh:acme/lib"):
        trust.require_source(source, policy=trust.TrustPolicy(git=("other/*",)))


def test_require_source_allows_local_within_roots(tmp_path: Path) -> None:
    base = tmp_path / "project"
    base.mkdir()
    inside = base / "skills" / "one"
    inside.mkdir(parents=True)
    extra = tmp_path / "extra"
    extra.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    (other / "skill").mkdir()
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "skill").mkdir()

    local = LocalSource(locator="./skills/one", path=Path("./skills/one"))
    trust.require_source(local, policy=trust.TrustPolicy(), base=base)
    trust.require_source(
        LocalSource(locator=str(inside), path=inside),
        policy=trust.TrustPolicy(),
        base=base,
        extra_roots=[extra],
    )
    trust.require_source(
        LocalSource(locator=str(other / "skill"), path=other / "skill"),
        policy=trust.TrustPolicy(paths=(str(other),)),
        base=base,
    )
    outside = LocalSource(locator=str(other / "skill"), path=other / "skill")
    with pytest.raises(ConfigError, match="trust-add --path"):
        trust.require_source(outside, policy=trust.TrustPolicy(paths=(str(shared),)), base=base)


def test_require_source_extra_roots_allow_paths_outside_base(tmp_path: Path) -> None:
    base = tmp_path / "base"
    base.mkdir()
    extra = tmp_path / "extra"
    extra.mkdir()
    skill = extra / "skill"
    skill.mkdir()
    trust.require_source(
        LocalSource(locator=str(skill), path=skill),
        policy=trust.TrustPolicy(),
        base=base,
        extra_roots=[extra],
    )
