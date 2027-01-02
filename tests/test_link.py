"""Tests for exporting skillsets into agent-native directories."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from dulwich import porcelain

from skillsets_mcp import cache, catalog, trust
from skillsets_mcp import link as link_module
from skillsets_mcp.cache import LockEntry, write_lock
from skillsets_mcp.config import Skillset
from skillsets_mcp.errors import CatalogError, ConfigError
from skillsets_mcp.link import LinkResult, link, unlink
from skillsets_mcp.sources import LocalSource

AUTHOR = b"Test <test@example.com>"


@pytest.mark.usefixtures("posix_link_mode")
def test_link_symlink_manifest_and_idempotent(tmp_path: Path, fake_home: Path) -> None:
    one = write_skill(tmp_path, "skills/one")
    two = write_skill(tmp_path, "skills/two")
    config = write_config(tmp_path)

    results = link(config, cwd=tmp_path, home=fake_home)

    assert len(results) == 1
    result = results[0]
    target = tmp_path / ".agents" / "skills"
    assert result == LinkResult(
        target=target.resolve(),
        skillset="demo",
        mode="symlink",
        linked=("one", "two"),
    )
    assert (target / "one").is_symlink()
    assert (target / "one").resolve() == one.resolve()
    assert (target / "two").resolve() == two.resolve()
    manifest = json.loads((target / link_module.MANIFEST).read_text(encoding="utf-8"))
    assert manifest["version"] == 1
    assert manifest["target"] == str(target.resolve())
    assert manifest["skillset"] == "demo"
    assert manifest["config"] == [str(config)]
    assert manifest["mode"] == "symlink"
    assert manifest["entries"]["one"] == {"source": str(one.resolve()), "mode": "symlink"}

    again = link(config, cwd=tmp_path, home=fake_home)[0]
    assert again.linked == ()
    assert again.unchanged == ("one", "two")
    assert again.replaced == ()

    discovered = link(cwd=tmp_path, home=fake_home, target=tmp_path / "discovered-target")[0]
    assert discovered.linked == ("one", "two")


@pytest.mark.usefixtures("posix_link_mode")
def test_link_copy_updates_replaces_and_retargets(tmp_path: Path, fake_home: Path) -> None:
    one = write_skill(tmp_path, "skills/one", "one")
    write_skill(tmp_path, "skills/two", "two")
    config = write_config(tmp_path)
    target = tmp_path / "target"

    first = link(config, target=target, copy=True, cwd=tmp_path, home=fake_home)[0]
    assert first.mode == "copy"
    assert first.linked == ("one", "two")
    assert not (target / "one").is_symlink()
    assert (target / "one" / "SKILL.md").is_file()
    manifest = json.loads((target / link_module.MANIFEST).read_text(encoding="utf-8"))
    assert manifest["entries"]["one"]["checksum"].startswith("sha256:")

    unchanged = link(config, target=target, copy=True, cwd=tmp_path, home=fake_home)[0]
    assert unchanged.unchanged == ("one", "two")

    (one / "SKILL.md").write_text(
        "---\nname: one\ndescription: changed\n---\n# one\nchanged\n",
        encoding="utf-8",
        newline="\n",
    )
    replaced = link(config, target=target, copy=True, cwd=tmp_path, home=fake_home)[0]
    assert replaced.replaced == ("one",)
    assert replaced.unchanged == ("two",)
    assert "changed" in (target / "one" / "SKILL.md").read_text(encoding="utf-8")

    switched = link(config, target=target, symlink=True, cwd=tmp_path, home=fake_home)[0]
    assert switched.mode == "symlink"
    assert switched.replaced == ("one", "two")
    assert (target / "one").is_symlink()
    assert (target / "two").is_symlink()

    copied = link(
        config,
        target=target,
        copy=True,
        cwd=tmp_path,
        home=fake_home,
    )[0]
    assert copied.replaced == ("one", "two")
    assert not (target / "one").is_symlink()


@pytest.mark.usefixtures("posix_link_mode")
def test_link_prunes_unchanged_and_drops_missing_entries(tmp_path: Path, fake_home: Path) -> None:
    write_skill(tmp_path, "skills/one")
    write_skill(tmp_path, "skills/two")
    config = write_config(
        tmp_path,
        '[skillsets.demo]\nsources = ["./skills/one", "./skills/two"]\n',
    )
    target = tmp_path / "target"
    link(config, target=target, cwd=tmp_path, home=fake_home)
    assert (target / "two").is_symlink()

    config.write_text('[skillsets.demo]\nsources = ["./skills/one"]\n', encoding="utf-8", newline="\n")
    without_prune = link(config, target=target, cwd=tmp_path, home=fake_home)[0]
    assert without_prune.pruned == ()
    assert (target / "two").is_symlink()

    pruned = link(config, target=target, prune=True, cwd=tmp_path, home=fake_home)[0]
    assert pruned.pruned == ("two",)
    assert not os.path.lexists(target / "two")
    manifest = json.loads((target / link_module.MANIFEST).read_text(encoding="utf-8"))
    assert list(manifest["entries"]) == ["one"]

    config.write_text(
        '[skillsets.demo]\nsources = ["./skills/one", "./skills/two"]\n',
        encoding="utf-8",
        newline="\n",
    )
    link(config, target=target, cwd=tmp_path, home=fake_home)
    (target / "two").unlink()
    config.write_text('[skillsets.demo]\nsources = ["./skills/one"]\n', encoding="utf-8", newline="\n")
    dropped = link(config, target=target, prune=True, cwd=tmp_path, home=fake_home)[0]
    assert dropped.pruned == ()
    manifest = json.loads((target / link_module.MANIFEST).read_text(encoding="utf-8"))
    assert list(manifest["entries"]) == ["one"]

    (target / "one").unlink()
    missing = link(config, target=target, prune=True, cwd=tmp_path, home=fake_home)[0]
    assert missing.linked == ("one",)
    assert missing.pruned == ()


@pytest.mark.usefixtures("posix_link_mode")
def test_link_conflicts_and_strict_preflight(tmp_path: Path, fake_home: Path) -> None:
    write_skill(tmp_path, "skills/one")
    write_skill(tmp_path, "skills/two")
    config = write_config(
        tmp_path,
        '[skillsets.demo]\nsources = ["./skills/one", "./skills/two"]\n',
    )
    target = tmp_path / "target"
    target.mkdir()
    (target / "one").write_text("mine", encoding="utf-8")

    result = link(config, target=target, cwd=tmp_path, home=fake_home)[0]
    assert result.conflicts == (("one", "exists and is not owned by skillsets-mcp"),)
    assert result.linked == ("two",)
    assert (target / "one").read_text(encoding="utf-8") == "mine"
    manifest = json.loads((target / link_module.MANIFEST).read_text(encoding="utf-8"))
    assert list(manifest["entries"]) == ["two"]

    strict_target = tmp_path / "strict"
    strict_target.mkdir()
    (strict_target / "one").write_text("mine", encoding="utf-8")
    with pytest.raises(ConfigError, match="refusing to link with conflicts"):
        link(config, target=strict_target, strict=True, cwd=tmp_path, home=fake_home)
    assert not (strict_target / "two").exists()

    one = tmp_path / "skills" / "one"
    other = write_skill(tmp_path, "other/one")
    (target / "one").unlink(missing_ok=True)
    os.symlink(one, target / "one", target_is_directory=True)
    os.unlink(target / "one")
    os.symlink(other, target / "one", target_is_directory=True)
    modified = link(config, target=target, cwd=tmp_path, home=fake_home)[0]
    assert modified.conflicts == (("one", "exists and is not owned by skillsets-mcp"),)

    # Own a link first, then tamper with it.
    tamper_target = tmp_path / "tamper"
    link(config, target=tamper_target, cwd=tmp_path, home=fake_home)
    (tamper_target / "one").unlink()
    os.symlink(other, tamper_target / "one", target_is_directory=True)
    tampered = link(config, target=tamper_target, cwd=tmp_path, home=fake_home)[0]
    assert tampered.conflicts == (("one", "was modified since the last link"),)
    with pytest.raises(ConfigError, match="refusing to link with conflicts"):
        link(config, target=tamper_target, strict=True, cwd=tmp_path, home=fake_home)


def test_link_copy_modified_and_prune_conflicts(tmp_path: Path, fake_home: Path) -> None:
    write_skill(tmp_path, "skills/one")
    write_skill(tmp_path, "skills/two")
    config = write_config(
        tmp_path,
        '[skillsets.demo]\nsources = ["./skills/one", "./skills/two"]\n',
    )
    target = tmp_path / "target"
    link(config, target=target, copy=True, cwd=tmp_path, home=fake_home)
    (target / "one" / "SKILL.md").write_text("hand edit", encoding="utf-8")

    modified = link(config, target=target, copy=True, cwd=tmp_path, home=fake_home)[0]
    assert modified.conflicts == (("one", "was modified since the last link"),)

    config.write_text('[skillsets.demo]\nsources = ["./skills/two"]\n', encoding="utf-8", newline="\n")
    pruned = link(config, target=target, copy=True, prune=True, cwd=tmp_path, home=fake_home)[0]
    assert pruned.pruned == ()
    assert ("one", "was modified since the last link — not pruned") in pruned.conflicts
    assert (target / "one" / "SKILL.md").read_text(encoding="utf-8") == "hand edit"
    manifest = json.loads((target / link_module.MANIFEST).read_text(encoding="utf-8"))
    assert "one" in manifest["entries"]


@pytest.mark.usefixtures("posix_link_mode")
def test_link_target_options_and_global_default(tmp_path: Path, fake_home: Path) -> None:
    write_skill(tmp_path, "skills/one")
    config = write_config(tmp_path)
    relative = tmp_path / "relative-target"
    explicit = tmp_path / "explicit"
    global_target = tmp_path / "global"

    results = link(
        [config],
        target=global_target,
        dirs=[Path("relative-target"), explicit, explicit],
        cwd=tmp_path,
        home=fake_home,
    )
    assert [result.target for result in results] == [
        global_target.resolve(),
        relative.resolve(),
        explicit.resolve(),
    ]

    global_results = link(config, global_=True, cwd=tmp_path, home=fake_home)
    assert global_results[0].target == (fake_home / ".agents" / "skills").resolve()
    assert (fake_home / ".agents" / "skills" / "one").is_symlink()

    # A second target with only existing conflicts still writes nothing new.
    empty_target = tmp_path / "empty-target"
    empty_target.mkdir()
    blocked = link(
        config,
        target=empty_target,
        dirs=[empty_target],
        cwd=tmp_path,
        home=fake_home,
        strict=False,
    )
    assert len(blocked) == 1


def test_link_refuses_bad_targets_modes_and_sources(
    tmp_path: Path,
    fake_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    os_with_name: Callable[[str], Any],
) -> None:
    write_skill(tmp_path, "skills/one")
    config = write_config(tmp_path)

    blocker = tmp_path / "blocker"
    blocker.write_text("file", encoding="utf-8")
    with pytest.raises(ConfigError, match="exists and is not a directory"):
        link(config, target=blocker, cwd=tmp_path, home=fake_home)

    with pytest.raises(ConfigError, match="it is inside skill source"):
        link(config, target=tmp_path / "skills" / "linked", cwd=tmp_path, home=fake_home)

    with pytest.raises(ConfigError, match="cannot be combined"):
        link(config, copy=True, symlink=True, cwd=tmp_path, home=fake_home)

    monkeypatch.setattr(link_module, "os", os_with_name("nt"))
    assert link_module._mode(copy=False, symlink=False) == "copy"
    with pytest.raises(ConfigError, match="not available on Windows"):
        link_module._mode(copy=False, symlink=True)


def test_link_lock_offline_trust_and_remote_entries(tmp_path: Path, fake_home: Path) -> None:
    write_skill(tmp_path, "skills/one")
    config = write_config(tmp_path)
    cache_root = tmp_path / "cache"

    with pytest.raises(ConfigError, match="lock file .* does not exist"):
        link(config, lock=tmp_path / "missing.lock", cwd=tmp_path, home=fake_home)
    with pytest.raises(ConfigError, match="lock file .* does not exist"):
        link(config, locked=True, cwd=tmp_path, home=fake_home)

    empty_lock = tmp_path / "empty.lock"
    write_lock(cache_root, {}, path=empty_lock)
    linked = link(
        config,
        lock=empty_lock,
        locked=True,
        offline=True,
        cwd=tmp_path,
        home=fake_home,
        cache_root=cache_root,
    )
    assert linked[0].linked == ("one",)

    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    write_skill(outside, "one")
    config.write_text(f"[skillsets.demo]\nsources = [{json.dumps(str(outside))}]\n", encoding="utf-8", newline="\n")
    with pytest.raises(ConfigError, match="is not trusted"):
        link(config, trusted_only=True, cwd=tmp_path, home=fake_home, cache_root=cache_root)

    config.write_text('[skillsets.demo]\nsources = ["./skills"]\n', encoding="utf-8", newline="\n")
    linked = link(
        config,
        target=tmp_path / "trusted-target",
        trusted_only=True,
        cwd=tmp_path,
        home=fake_home,
        cache_root=cache_root,
    )
    assert linked[0].linked == ("one",)


def test_link_git_sources_optional_and_remote_declarations(tmp_path: Path, fake_home: Path) -> None:
    repo = tmp_path / "library"
    init_repo(
        repo,
        {
            "skills/one/SKILL.md": "---\nname: one\ndescription: One.\n---\n# One\n",
            "skills/two/SKILL.md": "---\nname: two\ndescription: Two.\n---\n# Two\n",
        },
    )
    url = repo.as_uri()
    missing_url = (tmp_path / "missing").as_uri()
    config = tmp_path / "skillsets.local.toml"
    config.write_text(
        f"[skillsets.demo]\nsources = [{json.dumps(url)}]\n",
        encoding="utf-8",
        newline="\n",
    )
    cache_root = tmp_path / "cache"
    results = link(config, cwd=tmp_path, home=fake_home, cache_root=tmp_path / "target-cache")
    assert results[0].linked == ("one", "two")

    # Optional missing git source is skipped when offline; strict missing fails.
    config.write_text(
        f'[skillsets.demo]\nsources = ["./skills", {{ path = {json.dumps(missing_url)}, optional = true }}]\n',
        encoding="utf-8",
        newline="\n",
    )
    write_skill(tmp_path, "skills/local")
    skipped = link(config, offline=True, cwd=tmp_path, home=fake_home, cache_root=tmp_path / "cold")
    assert skipped[0].linked == ("local",)

    config.write_text(
        f"[skillsets.demo]\nsources = [{{ path = {json.dumps(missing_url)} }}]\n",
        encoding="utf-8",
        newline="\n",
    )
    with pytest.raises(Exception, match="offline: cache is missing"):
        link(config, offline=True, cwd=tmp_path, home=fake_home, cache_root=tmp_path / "cold")

    # A locked source with a wrong entry is left alone and fails resolution.
    lock = tmp_path / "locked.toml"
    source = url
    stale = LockEntry(url="https://example.invalid/other.git", ref="", commit="a" * 40, checksum=None)
    write_lock(cache_root, {source: stale}, path=lock)
    config.write_text('[skillsets.demo]\nsources = ["./skills/local"]\n', encoding="utf-8", newline="\n")
    linked = link(
        config,
        lock=lock,
        locked=True,
        cwd=tmp_path,
        home=fake_home,
        cache_root=cache_root,
        trusted_only=False,
    )
    assert linked[0].unchanged == ("local",)

    config.write_text(f"[skillsets.demo]\nsources = [{json.dumps(url)}]\n", encoding="utf-8", newline="\n")
    with pytest.raises(CatalogError):
        link(config, lock=lock, locked=True, cwd=tmp_path, home=fake_home, cache_root=cache_root)

    # Local remote declaration recurses into its own sources.
    remote = tmp_path / "remote"
    remote.mkdir()
    (remote / "skillsets.toml").write_text(
        '[skillsets.inner]\nsources = ["./inner-skills"]\n',
        encoding="utf-8",
        newline="\n",
    )
    write_skill(remote, "inner-skills/nested")
    config.write_text(
        '[skillsets.demo]\nsources = [{ path = "./remote", kind = "skillsets" }]\n',
        encoding="utf-8",
        newline="\n",
    )
    linked = link(config, cwd=tmp_path, home=fake_home, cache_root=tmp_path / "cache2")
    assert linked[0].linked == ("nested",)

    # An invalid remote declaration is caught during bootstrap and fails resolution.
    (remote / "skillsets.toml").write_text("not = [valid", encoding="utf-8", newline="\n")
    with pytest.raises(CatalogError):
        link(config, cwd=tmp_path, home=fake_home, cache_root=tmp_path / "cache2")


def test_link_remote_config_entry_and_trust_denial(tmp_path: Path, fake_home: Path) -> None:
    repo = tmp_path / "config-repo"
    init_repo(
        repo,
        {
            "skillsets.toml": '[skillsets.remote]\nsources = ["./skills"]\n',
            "skills/one/SKILL.md": "---\nname: one\ndescription: One.\n---\n# One\n",
        },
    )
    url = repo.as_uri()
    cache_root = tmp_path / "cache"

    with pytest.raises(ConfigError, match="is not trusted"):
        link(
            url,
            trusted_only=True,
            cwd=tmp_path,
            home=fake_home,
            cache_root=cache_root,
        )

    trust.add_trust(url, home=fake_home)
    results = link(
        url,
        trusted_only=True,
        cwd=tmp_path,
        home=fake_home,
        cache_root=cache_root,
    )
    assert results[0].linked == ("one",)


def init_repo(root: Path, files: dict[str, str]) -> str:
    repo = porcelain.init(str(root))
    for relative, content in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
    porcelain.add(repo, paths=list(files))
    commit = porcelain.commit(repo, message=b"initial", author=AUTHOR, committer=AUTHOR)
    return commit.decode()


def test_link_covers_manifest_validation_errors(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    path = target / link_module.MANIFEST

    path.write_text("{", encoding="utf-8")
    with pytest.raises(ConfigError, match="Expecting property name"):
        link_module._read_manifest(target)

    path.write_text("[]", encoding="utf-8")
    with pytest.raises(ConfigError, match="invalid link manifest"):
        link_module._read_manifest(target)

    path.write_text(json.dumps({"version": 2, "target": str(target), "entries": {}}), encoding="utf-8")
    with pytest.raises(ConfigError, match="unsupported link manifest version"):
        link_module._read_manifest(target)

    bad_payloads: list[tuple[dict[str, Any], str]] = [
        ({"version": 1, "entries": {}}, "belongs to another target"),
        (
            {"version": 1, "target": str(target), "entries": []},
            "'entries' must be an object",
        ),
        (
            {"version": 1, "target": str(target), "entries": {"bad/name": {}}},
            "invalid entry name",
        ),
        (
            {"version": 1, "target": str(target), "entries": {"one": "x"}},
            "must be an object",
        ),
        (
            {"version": 1, "target": str(target), "entries": {"one": {"mode": "symlink"}}},
            "has no source",
        ),
        (
            {
                "version": 1,
                "target": str(target),
                "entries": {"one": {"source": "/x", "mode": "weird"}},
            },
            "invalid mode",
        ),
        (
            {
                "version": 1,
                "target": str(target),
                "entries": {"one": {"source": "/x", "mode": "symlink", "checksum": 1}},
            },
            "invalid checksum",
        ),
        (
            {
                "version": 1,
                "target": str(target),
                "entries": {"one": {"source": "/x", "mode": "copy"}},
            },
            "missing its checksum",
        ),
        (
            {"version": 1, "target": str(target), "entries": {}, "skillset": 1},
            "invalid link manifest fields",
        ),
        (
            {"version": 1, "target": str(target), "entries": {}, "config": ["ok", 1]},
            "'config' must be a list of strings",
        ),
    ]
    for payload, message in bad_payloads:
        path.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(ConfigError, match=message):
            link_module._read_manifest(target)

    path.unlink()
    path.mkdir()
    with pytest.raises(ConfigError, match="cannot read"):
        link_module._read_manifest(target)
    path.rmdir()


@pytest.mark.usefixtures("posix_link_mode")
def test_link_unlink_drops_missing_keeps_modified_and_cleans(tmp_path: Path, fake_home: Path) -> None:
    write_skill(tmp_path, "skills/one")
    write_skill(tmp_path, "skills/two")
    config = write_config(
        tmp_path,
        '[skillsets.demo]\nsources = ["./skills/one", "./skills/two"]\n',
    )
    target = tmp_path / "target"
    link(config, target=target, copy=True, cwd=tmp_path, home=fake_home)
    missing_target = tmp_path / "never-created"
    empty = unlink(target=missing_target, cwd=tmp_path, home=fake_home)[0]
    assert empty.removed == ()
    assert empty.skillset == ""

    # Missing entry is dropped; a modified copy is kept and reported.
    (target / "one").rename(target / "renamed")
    (target / "two" / "SKILL.md").write_text("edited", encoding="utf-8")
    result = unlink(target=target, cwd=tmp_path, home=fake_home)[0]
    assert result.removed == ()
    assert result.conflicts == (("two", "was modified since the last link"),)
    manifest = json.loads((target / link_module.MANIFEST).read_text(encoding="utf-8"))
    assert list(manifest["entries"]) == ["two"]

    with pytest.raises(ConfigError, match="refusing to unlink with conflicts"):
        unlink(target=target, strict=True, cwd=tmp_path, home=fake_home)

    (target / "two").rename(target / "two-gone")
    cleaned = unlink(target=target, cwd=tmp_path, home=fake_home)[0]
    assert cleaned.conflicts == ()
    assert not (target / link_module.MANIFEST).exists()

    clean_target = tmp_path / "clean"
    link(config, target=clean_target, cwd=tmp_path, home=fake_home)
    removed = unlink(target=clean_target, cwd=tmp_path, home=fake_home)[0]
    assert removed.removed == ("one", "two")
    assert not (clean_target / link_module.MANIFEST).exists()


def test_owned_unchanged_and_remove_edge_cases(tmp_path: Path) -> None:
    write_skill(tmp_path, "skills/one")
    symlink = tmp_path / "symlink"
    os.symlink(tmp_path / "skills" / "one", symlink, target_is_directory=True)
    assert link_module._owned_unchanged(symlink, link_module._Entry(source="/elsewhere", mode="symlink")) is False
    assert link_module._owned_unchanged(symlink, link_module._Entry(source="/elsewhere", mode="copy", checksum="x")) is False
    assert link_module._owned_unchanged(tmp_path / "missing", link_module._Entry(source="x", mode="symlink")) is False
    assert link_module._owned_unchanged(symlink, link_module._Entry(source=str(tmp_path), mode="symlink")) is False
    relative_target = tmp_path / "relative-target"
    relative_target.mkdir()
    os.symlink("../skills/one", relative_target / "one", target_is_directory=True)
    assert link_module._owned_unchanged(
        relative_target / "one",
        link_module._Entry(source=str(tmp_path / "skills" / "one"), mode="symlink"),
    )
    copy_dir = tmp_path / "copy-dir"
    copy_dir.mkdir()
    assert link_module._owned_unchanged(copy_dir, link_module._Entry(source="x", mode="copy")) is False
    assert link_module._owned_unchanged(copy_dir, link_module._Entry(source="x", mode="symlink")) is False
    file_path = tmp_path / "plain-file"
    file_path.write_text("x", encoding="utf-8")
    link_module._remove_owned(file_path, link_module._Entry(source="x", mode="copy", checksum="x"))
    assert not file_path.exists()
    with pytest.MonkeyPatch.context() as m:
        m.setattr(link_module.os, "readlink", lambda _: (_ for _ in ()).throw(OSError("boom")))
        assert link_module._owned_unchanged(symlink, link_module._Entry(source=str(tmp_path), mode="symlink")) is False
        m.setattr(link_module, "content_checksum", lambda _: (_ for _ in ()).throw(OSError("boom")))
        assert link_module._owned_unchanged(copy_dir, link_module._Entry(source="x", mode="copy", checksum="x")) is False

    assert link_module._unprefix_windows("plain") == "plain"
    assert link_module._unprefix_windows("\\\\?\\C:\\skills\\one") == "C:\\skills\\one"
    assert link_module._unprefix_windows("\\\\?\\UNC\\host\\share") == "\\\\host\\share"
    with pytest.MonkeyPatch.context() as m:
        m.setattr(link_module.os, "readlink", lambda _: "/nowhere/other")
        assert link_module._owned_unchanged(
            symlink,
            link_module._Entry(source=str(tmp_path / "skills" / "one"), mode="symlink"),
        )
        assert (
            link_module._owned_unchanged(
                symlink,
                link_module._Entry(source="/nowhere/source", mode="symlink"),
            )
            is False
        )


def test_link_reports_missing_directory_from_resolution(tmp_path: Path) -> None:
    skill_path = write_skill(tmp_path, "skills/one")
    skills = catalog.discover_skills(tmp_path / "skills", source=None)
    report = catalog.SourceReport(
        skillset="demo",
        source=__import__("skillsets_mcp.sources", fromlist=["LocalSource"]).LocalSource(
            locator=str(skill_path),
            path=skill_path,
        ),
        root=tmp_path / "skills",
        skills=(),
    )
    resolution = catalog.Resolution(
        skillset=Skillset(name="demo", sources=(), base=tmp_path),
        sources=(report,),
        skills=tuple(skills),
    )
    with pytest.raises(ConfigError, match="no directory recorded"):
        link_module._desired(resolution)

    entries = [(skills[0], skill_path)]
    source = LocalSource(locator=str(skill_path), path=skill_path, select=("nomatch",))
    with pytest.raises(CatalogError, match="matched no skills"):
        catalog.filter_skill_entries(entries, source)


@pytest.mark.usefixtures("posix_link_mode")
def test_link_direct_source_stack_and_git_exclude(tmp_path: Path, fake_home: Path) -> None:
    repo = tmp_path / "repo"
    porcelain.init(str(repo))
    write_skill(repo, "skills/one")
    write_config(repo)
    target = repo / ".agents" / "skills"

    result = link(repo / "skillsets.local.toml", target=target, cwd=repo, home=fake_home)[0]
    assert result.linked == ("one",)
    exclude = repo / ".git" / "info" / "exclude"
    text = exclude.read_text(encoding="utf-8")
    assert link_module._EXCLUDE_START in text
    assert "/.agents/skills/one" in text
    assert "/.agents/skills/.skillsets-links.json" in text

    # Rerun with no changes does not rewrite the exclude file.
    before = exclude.stat().st_mtime_ns
    link(repo / "skillsets.local.toml", target=target, cwd=repo, home=fake_home)
    assert exclude.stat().st_mtime_ns == before

    unlink(target=target, cwd=repo, home=fake_home)
    assert link_module._EXCLUDE_START not in exclude.read_text(encoding="utf-8")

    # Existing exclude content is preserved around the block.
    exclude.write_text("keep-me\n", encoding="utf-8")
    link(repo / "skillsets.local.toml", target=target, cwd=repo, home=fake_home)
    assert exclude.read_text(encoding="utf-8").startswith("keep-me\n")

    # A .git file (worktree) or symlink is not touched.
    with pytest.MonkeyPatch.context() as m:
        m.setattr(link_module.git, "repo_root", lambda _: repo)
        (repo / ".git").rename(repo / ".git-dir")
        (repo / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
        link(repo / "skillsets.local.toml", target=repo / "worktree-target", cwd=repo, home=fake_home)
        assert (repo / ".git").read_text(encoding="utf-8") == "gitdir: elsewhere\n"
        (repo / ".git").unlink()
        (repo / ".git-dir").rename(repo / ".git")

        unrelated = tmp_path / "unrelated"
        (unrelated / ".git").mkdir(parents=True)
        m.setattr(link_module.git, "repo_root", lambda _: unrelated)
        link(
            repo / "skillsets.local.toml",
            target=repo / "unrelated-target",
            cwd=repo,
            home=fake_home,
        )

        # OSError while reading an existing exclude ignores the update.
        exclude = repo / ".git" / "info" / "exclude"
        original_read = Path.read_text

        def fail_read(self: Path, *args: Any, **kwargs: Any) -> str:
            if self == exclude:
                raise OSError("cannot read")
            return original_read(self, *args, **kwargs)

        m.setattr(link_module.git, "repo_root", lambda _: repo)
        m.setattr(Path, "read_text", fail_read)
        link(repo / "skillsets.local.toml", target=repo / "oserror-target", cwd=repo, home=fake_home)

    assert link_module._rewrite_exclude("before\n# >>> skillsets-mcp link\nfoo\n", []) == ("before\n", True)
    assert link_module._rewrite_exclude("", []) == ("", False)
    assert link_module._rewrite_exclude("# >>> skillsets-mcp link\nfoo\n# <<< skillsets-mcp link\n", ["/x"])[0] == (
        "# >>> skillsets-mcp link\n/x\n# <<< skillsets-mcp link\n"
    )


def write_config(tmp_path: Path, text: str = '[skillsets.demo]\nsources = ["./skills"]\n') -> Path:
    path = tmp_path / "skillsets.local.toml"
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def test_link_direct_ensure_source_stack_guard(tmp_path: Path) -> None:
    path = write_skill(tmp_path, "skills/one")
    missing = __import__("skillsets_mcp.sources", fromlist=["LocalSource"]).LocalSource(
        locator=str(tmp_path / "missing-remote"),
        path=tmp_path / "missing-remote",
        kind="skillsets",
        optional=True,
    )
    link_module._ensure_source(
        None,
        missing,
        tmp_path / "cache",
        stack=(),
        lock_state=cache.LockState(entries={}, locked=False, path=tmp_path / "lock"),
        offline=False,
        policy=None,
        roots=(),
    )
    source = __import__("skillsets_mcp.sources", fromlist=["LocalSource"]).LocalSource(
        locator=str(path),
        path=path,
        kind="skillsets",
    )
    link_module._ensure_source(
        None,
        source,
        tmp_path / "cache",
        stack=(source.locator,),
        lock_state=cache.LockState(entries={}, locked=False, path=tmp_path / "lock"),
        offline=False,
        policy=None,
        roots=(),
    )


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
