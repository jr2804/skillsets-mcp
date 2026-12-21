"""Tests for installing a configuration from a repository."""

from __future__ import annotations

import os
import shutil
from dataclasses import replace
from pathlib import Path

import pytest
from dulwich import porcelain

from skillsets_mcp import install as installer
from skillsets_mcp import sources
from skillsets_mcp.config import Config, Skillset, load_config
from skillsets_mcp.errors import CatalogError, ConfigError
from skillsets_mcp.sources import LocalSource

CONFIG = """\
[skillsets.base]
sources = ["gh:acme/lib/base"]

[skillsets.layered]
include = ["base"]
sources = ["https://gitlab.example/tools/skills"]

[skillsets.alpha]
title = "Alpha Writer"
description = "The alpha skillset."
include = ["base"]

[skillsets.beta]
title = "Beta Writer"
include = ["layered"]
"""

FOREIGN_REF = CONFIG.replace('"https://gitlab.example/tools/skills"', '{ path = "https://gitlab.example/tools/skills", ref = "v1" }')

#: Two repositories declaring the same skillset over a source neither of them owns, so
#: the rendered tables are identical and only the file's owner tells them apart.
SAME_NAME = """\
[skillsets.all]
title = "All"
description = "Everything this repository offers."
sources = ["https://gitlab.example/tools/skills"]
"""

#: Every shape an installed file must survive: `install` writes TOML that
#: `load_config` re-reads, whatever the sources looked like in the repository.
ROUND_TRIP_CASES = {
    "several-skillsets": (CONFIG, "https://github.com/acme/lib.git"),
    "local-source": (CONFIG.replace('"gh:acme/lib/base"', '"./skills/base"'), "https://github.com/acme/lib.git"),
    "foreign-ref": (FOREIGN_REF, "https://github.com/acme/lib.git"),
    "inline-ref": (CONFIG.replace('"https://gitlab.example/tools/skills"', '"gh:acme/other@v1"'), "https://github.com/acme/lib.git"),
    "tree-url": (
        CONFIG.replace('"https://gitlab.example/tools/skills"', '"https://gitlab.example/tools/skills/tree/v2/skills/x"'),
        "https://github.com/acme/lib.git",
    ),
    "repository-root": (CONFIG.replace('"gh:acme/lib/base"', '"."'), "https://github.com/acme/lib.git"),
    "no-remote": (CONFIG.replace('"gh:acme/lib/base"', '"./skills/base"'), None),
}


@pytest.mark.parametrize("case", ROUND_TRIP_CASES)
def test_render_round_trips_through_load_config(tmp_path: Path, case: str) -> None:
    text, url = ROUND_TRIP_CASES[case]
    probe = probe_of(tmp_path, text, url=url)
    written = round_trip(tmp_path, probe, declared(probe))
    prefix = "acme-lib" if url else "lib"
    assert sorted(written.skillsets) == [f"{prefix}-{name}" for name in ("alpha", "base", "beta", "layered")]


def test_render_pins_repository_sources(tmp_path: Path) -> None:
    probe = probe_of(tmp_path)
    rendered = installer.render(probe, declared(probe), pin="commit")
    assert 'sources = ["gh:acme/lib/base@abc123"]' in rendered
    assert '[skillsets."acme-lib-base"]' in rendered


def test_render_rewrites_local_sources(tmp_path: Path) -> None:
    text = CONFIG.replace('"gh:acme/lib/base"', '"./skills/base"')
    probe = probe_of(tmp_path, text)
    (probe.root / "skills" / "base").mkdir(parents=True)
    rendered = installer.render(probe, declared(probe), pin="commit")
    assert 'sources = ["gh:acme/lib/base@abc123"]' in rendered


def test_render_rewrites_local_sources_without_a_remote(tmp_path: Path) -> None:
    text = CONFIG.replace('"gh:acme/lib/base"', '"./skills/base"')
    probe = probe_of(tmp_path, text, url=None)
    rendered = installer.render(probe, declared(probe), pin="commit")
    assert f'sources = ["{(probe.root / "skills" / "base").as_posix()}"]' in rendered


def test_render_rejects_local_sources_outside(tmp_path: Path) -> None:
    text = CONFIG.replace('"gh:acme/lib/base"', '"../outside"')
    probe = probe_of(tmp_path, text)
    with pytest.raises(ConfigError, match="outside the repository"):
        installer.render(probe, declared(probe), pin="commit")


def test_render_resolves_a_relative_source_from_the_declaring_file(tmp_path: Path) -> None:
    """A `skillsets/*.toml` file pointing at `../skills` must render, not be rejected."""
    root = tmp_path / "repo"
    (root / "skillsets").mkdir(parents=True)
    (root / "skills" / "base").mkdir(parents=True)
    file = root / "skillsets" / "alpha.toml"
    file.write_text(
        '[skillsets.base]\nsources = ["../skills/base"]\n\n[skillsets.alpha]\ninclude = ["base"]\n',
        encoding="utf-8",
        newline="\n",
    )
    probe = installer.Probe(
        root=root,
        owner="acme",
        name="lib",
        url="https://github.com/acme/lib.git",
        commit="abc123",
        config_files=(file,),
        config=load_config([file]),
    )
    rendered = installer.render(probe, declared(probe), pin="commit")
    assert 'sources = ["gh:acme/lib/base@abc123"]' in rendered


def test_render_still_rejects_a_relative_source_escaping_from_a_subdirectory(tmp_path: Path) -> None:
    """Resolving from the declaring file must not become a way out of the repository."""
    root = tmp_path / "repo"
    (root / "skillsets").mkdir(parents=True)
    file = root / "skillsets" / "alpha.toml"
    text = '[skillsets.base]\nsources = ["../../outside"]\n\n[skillsets.alpha]\ninclude = ["base"]\n'
    file.write_text(text, encoding="utf-8", newline="\n")
    probe = replace(probe_of(tmp_path, text), config_files=(file,), config=load_config([file]))
    with pytest.raises(ConfigError, match="outside the repository"):
        installer.render(probe, declared(probe), pin="commit")


def test_render_rejects_a_file_url_source(tmp_path: Path) -> None:
    text = CONFIG.replace('"gh:acme/lib/base"', '"file:///etc/skills"')
    probe = probe_of(tmp_path, text)
    with pytest.raises(ConfigError, match="local path, not a repository"):
        installer.render(probe, declared(probe), pin="commit")


def test_render_keeps_foreign_sources(tmp_path: Path) -> None:
    text = CONFIG.replace(
        '"https://gitlab.example/tools/skills"',
        '{ path = "https://gitlab.example/tools/skills", ref = "v1", optional = true }',
    )
    probe = probe_of(tmp_path, text)
    rendered = installer.render(probe, declared(probe), pin="commit")
    assert '{ path = "https://gitlab.example/tools/skills", ref = "v1", optional = true }' in rendered


def test_render_keeps_a_foreign_subdirectory_source(tmp_path: Path) -> None:
    text = CONFIG.replace('"https://gitlab.example/tools/skills"', '{ path = "gh:acme/other/extra", optional = true }')
    probe = probe_of(tmp_path, text)
    rendered = installer.render(probe, declared(probe), pin="commit")
    assert '{ path = "gh:acme/other/extra", optional = true }' in rendered
    assert sorted(round_trip(tmp_path, probe, declared(probe)).skillsets) == [
        "acme-lib-alpha",
        "acme-lib-base",
        "acme-lib-beta",
        "acme-lib-layered",
    ]


def test_source_signature_ignores_a_path_pin_and_keeps_options() -> None:
    first = installer._source_signature({"path": "gh:acme/lib/base@abc", "optional": True})
    second = installer._source_signature({"path": "gh:acme/lib/base@def", "optional": True})
    assert first == second
    assert installer._source_signature({"path": "gh:acme/lib/base@abc", "optional": True}) != installer._source_signature({"path": "gh:acme/lib/base@abc"})


def test_render_foreign_url_with_options_and_kind(tmp_path: Path) -> None:
    text = (
        "[skillsets.all]\n"
        'sources = [{ path = "https://gitlab.example/tools/skills", optional = true, '
        'select = ["a*", "b*"], exclude = "re:^c" }, '
        '{ path = "https://gitlab.example/tools/other", kind = "skillsets" }]\n'
    )
    probe = probe_of(tmp_path, text)
    rendered = installer.render(probe, declared(probe), pin="commit")
    assert '{ path = "https://gitlab.example/tools/skills", optional = true, select = ["a*", "b*"], exclude = "re:^c" }' in rendered
    assert '{ path = "https://gitlab.example/tools/other", kind = "skillsets" }' in rendered


def test_render_unknown_host_falls_back_to_url_locators(tmp_path: Path) -> None:
    url = "https://git.example.com/acme/lib.git"
    text = (
        '[skillsets.plain]\nsources = ["https://git.example.com/acme/lib.git"]\n\n'
        '[skillsets.sub]\nsources = ["https://git.example.com/acme/lib/tree/main/skills/base"]\n\n'
        '[skillsets.local]\nsources = ["./skills/base"]\n\n'
        '[skillsets.root]\nsources = ["."]\n'
    )
    probe = probe_of(tmp_path, text, url=url)
    (probe.root / "skills" / "base").mkdir(parents=True)
    rendered = installer.render(probe, declared(probe), pin="commit")
    assert "https://git.example.com/acme/lib.git@abc123" in rendered
    assert "https://git.example.com/acme/lib/tree/abc123/skills/base" in rendered
    assert "https://git.example.com/acme/lib.git@abc123" in rendered
    pinned_none = installer.render(probe, declared(probe), pin="none")
    assert "https://git.example.com/acme/lib.git" in pinned_none
    assert installer._backend_for_url(None, {}) is None


def test_render_same_repo_by_url_uses_the_matching_backend(tmp_path: Path) -> None:
    text = '[skillsets.all]\nsources = ["https://github.com/acme/lib/tree/main/skills/base"]\n'
    probe = probe_of(tmp_path, text)
    rendered = installer.render(probe, declared(probe), pin="commit")
    assert 'sources = ["gh:acme/lib//skills/base@abc123"]' in rendered


def test_render_shares_children_once(tmp_path: Path) -> None:
    probe = probe_of(tmp_path)
    rendered = installer.render(probe, declared(probe), pin="commit")
    assert rendered.count('[skillsets."acme-lib-base"]') == 1
    assert 'include = ["acme-lib-layered"]' in rendered


def test_render_omits_an_empty_description(tmp_path: Path) -> None:
    probe = probe_of(tmp_path)
    rendered = installer.render(probe, (probe.config.skillsets["beta"],), pin="commit")
    assert 'description = ""' not in rendered
    assert 'title = "Beta Writer"' in rendered


def test_render_namespaces_every_name(tmp_path: Path) -> None:
    probe = probe_of(tmp_path)
    rendered = installer.render(probe, declared(probe), pin="commit", namespace="acme")
    assert '[skillsets."acme-base"]' in rendered
    assert '[skillsets."acme-layered"]' in rendered
    assert 'include = ["acme-base"]' in rendered
    assert '[skillsets."acme-alpha"]' in rendered
    assert "gh:acme/lib/base@abc123" in rendered
    assert "acme-acme-lib" not in rendered


def test_render_without_a_namespace_is_unchanged(tmp_path: Path) -> None:
    probe = probe_of(tmp_path)
    plain = installer.render(probe, declared(probe), pin="commit")
    assert plain == installer.render(probe, declared(probe), pin="commit", namespace=None)


def test_render_namespaced_round_trips(tmp_path: Path) -> None:
    probe = probe_of(tmp_path)
    written = round_trip(tmp_path, probe, declared(probe), namespace="acme")
    assert sorted(written.skillsets) == ["acme-alpha", "acme-base", "acme-beta", "acme-layered"]


@pytest.mark.parametrize("bad", ["", "has space", "sla/sh", "ünï"])
def test_namespace_is_validated(tmp_path: Path, bad: str) -> None:
    probe = probe_of(tmp_path)
    with pytest.raises(CatalogError, match="invalid namespace"):
        installer.render(probe, declared(probe), pin="commit", namespace=bad)


def test_install_validates_the_namespace(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    with pytest.raises(CatalogError, match="invalid namespace"):
        installer.install(str(root), to=tmp_path / "x.toml", namespace="not a name")


def test_pin_variants(tmp_path: Path) -> None:
    probe = probe_of(tmp_path)
    assert installer._pin(probe, pin="none", ref=None) is None
    assert installer._pin(probe, pin="commit", ref=None) == "abc123"
    with pytest.raises(ConfigError, match="unknown pin"):
        installer._pin(probe, pin="branch", ref=None)
    with pytest.raises(ConfigError, match="at a tag"):
        installer._pin(probe, pin="tag", ref=None)
    with pytest.raises(ConfigError, match="is not a tag"):
        installer._pin(probe, pin="tag", ref="v2")


def test_pin_reads_the_exact_tag_and_rejects_a_branch(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    porcelain.tag_create(str(root), "v1")
    probe = installer.probe(str(root))
    assert installer._pin(probe, pin="tag", ref="v1") == "v1"
    with pytest.raises(ConfigError, match="is not a tag at acme/lib's HEAD"):
        installer._pin(probe, pin="tag", ref="main")


def test_header_describes_the_pin_it_wrote(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    porcelain.tag_create(str(root), "v1")
    target = tmp_path / "installed.toml"
    installer.install(str(root), to=target)
    commit = installer.probe(str(root)).commit
    text = target.read_text(encoding="utf-8")
    assert text.startswith(f"{installer.MARKER} from acme/lib@{commit}.")
    assert installer.PIN_COMMENT in text
    installer.install(str(root), to=tmp_path / "tagged.toml", pin="tag")
    tagged = (tmp_path / "tagged.toml").read_text(encoding="utf-8")
    assert tagged.startswith(f"{installer.MARKER} from acme/lib@v1.")
    assert installer.PIN_COMMENT not in tagged
    installer.install(str(root), to=tmp_path / "floating.toml", pin="none")
    assert (tmp_path / "floating.toml").read_text(encoding="utf-8").startswith(f"{installer.MARKER} from acme/lib (unpinned).")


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
    assert probe.temporary is None
    assert probe.config_files == (root / "skillsets.toml",)


def test_probe_local_repository_without_a_remote(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo", remote=None)
    probe = installer.probe(str(root))
    assert probe.url is None
    assert probe.owner is None


def test_probe_reads_pyproject_paths(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    (root / "pyproject.toml").write_text('[tool.skillsets]\nconfigs = ["skillsets.toml"]\n', encoding="utf-8", newline="\n")
    assert installer.probe(str(root)).config_files == (root / "skillsets.toml",)


def test_probe_ignores_a_pyproject_without_the_table(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    (root / "pyproject.toml").write_text("[project]\nname = 'demo'\n", encoding="utf-8", newline="\n")
    assert installer.probe(str(root)).config_files == (root / "skillsets.toml",)


def test_probe_ignores_a_pyproject_table_without_configs(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    (root / "pyproject.toml").write_text("[tool.skillsets]\npublished = true\n", encoding="utf-8", newline="\n")
    assert installer.probe(str(root)).config_files == (root / "skillsets.toml",)


def test_probe_rejects_a_bad_pyproject_table(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    (root / "pyproject.toml").write_text("[tool.skillsets]\nconfigs = 'one.toml'\n", encoding="utf-8", newline="\n")
    with pytest.raises(ConfigError, match="list of paths"):
        installer.probe(str(root))


def test_probe_rejects_a_missing_pyproject_config(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    (root / "pyproject.toml").write_text('[tool.skillsets]\nconfigs = ["missing.toml"]\n', encoding="utf-8", newline="\n")
    with pytest.raises(ConfigError, match="missing file"):
        installer.probe(str(root))


def test_probe_rejects_a_pyproject_config_outside_the_repository(tmp_path: Path) -> None:
    """A repository may not make the probe read a file it does not own."""
    root = git_repo(tmp_path / "repo")
    outside = tmp_path / "outside.toml"
    outside.write_text(CONFIG, encoding="utf-8", newline="\n")
    (root / "pyproject.toml").write_text('[tool.skillsets]\nconfigs = ["../outside.toml"]\n', encoding="utf-8", newline="\n")
    with pytest.raises(ConfigError, match="outside the repository"):
        installer.probe(str(root))


@pytest.mark.parametrize("variant", ["mine.local.toml", ".mine.toml", ".mine.local.toml"])
def test_probe_rejects_a_pyproject_config_naming_a_local_variant(tmp_path: Path, variant: str) -> None:
    """The advertised file must not be an author's local override, in any spelling."""
    root = git_repo(tmp_path / "repo")
    (root / "skillsets").mkdir()
    (root / "skillsets" / variant).write_text(CONFIG, encoding="utf-8", newline="\n")
    (root / "pyproject.toml").write_text(f'[tool.skillsets]\nconfigs = ["skillsets/{variant}"]\n', encoding="utf-8", newline="\n")
    with pytest.raises(ConfigError, match="machine-local"):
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


def test_probe_reads_the_config_directory(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    (root / "skillsets.toml").unlink()
    directory = root / ".config" / "skillsets"
    directory.mkdir(parents=True)
    (directory / "config.toml").write_text('[skillsets.base]\nsources = ["./skills"]\n', encoding="utf-8", newline="\n")
    (directory / "conf.d").mkdir()
    dropin = directory / "conf.d" / "extra.toml"
    dropin.write_text('[skillsets.all]\ntitle = "Everything"\ninclude = ["base"]\n', encoding="utf-8", newline="\n")
    probe = installer.probe(str(root))
    assert probe.config_files == (directory / "config.toml", dropin)
    assert sorted(probe.config.skillsets) == ["all", "base"]


def test_probe_reads_a_skillsets_directory(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    (root / "skillsets.toml").unlink()
    (root / "skillsets").mkdir()
    (root / "skillsets" / "one.toml").write_text(CONFIG, encoding="utf-8", newline="\n")
    assert installer.probe(str(root)).config_files == (root / "skillsets" / "one.toml",)


def test_probe_merges_the_directory_and_the_single_file(tmp_path: Path) -> None:
    """A repository that keeps both spellings is read once, and the closer definition wins."""
    root = git_repo(tmp_path / "repo")
    (root / "skillsets").mkdir()
    (root / "skillsets" / "one.toml").write_text('[skillsets.base]\nsources = ["./skills"]\n', encoding="utf-8", newline="\n")
    probe = installer.probe(str(root))
    assert probe.config_files == (root / "skillsets" / "one.toml", root / "skillsets.toml")
    assert isinstance(probe.config.skillsets["base"].sources[0], LocalSource)


def test_probe_reads_the_dot_config_file(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    (root / "skillsets.toml").unlink()
    (root / ".config").mkdir()
    written = root / ".config" / "skillsets.toml"
    written.write_text(CONFIG, encoding="utf-8", newline="\n")
    assert installer.probe(str(root)).config_files == (written,)


def test_probe_skips_machine_local_dropins(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    (root / "skillsets.toml").unlink()
    directory = root / ".config" / "skillsets"
    directory.mkdir(parents=True)
    (directory / "config.local.toml").write_text(CONFIG, encoding="utf-8", newline="\n")
    (directory / "conf.d").mkdir()
    shared = directory / "conf.d" / "shared.toml"
    shared.write_text(CONFIG, encoding="utf-8", newline="\n")
    (directory / "conf.d" / "shared.local.toml").write_text(CONFIG, encoding="utf-8", newline="\n")
    assert installer.probe(str(root)).config_files == (shared,)


def test_probe_skips_the_hidden_local_spellings(tmp_path: Path) -> None:
    """`config.toml` is outranked by `config.local.toml`, `.config.toml` and `.config.local.toml`.

    All three are one machine's overrides; probing them beside the shared file would
    report every skillset in it twice.
    """
    root = git_repo(tmp_path / "repo")
    (root / "skillsets.toml").unlink()
    directory = root / ".config" / "skillsets"
    directory.mkdir(parents=True)
    shared = directory / "config.toml"
    shared.write_text(CONFIG, encoding="utf-8", newline="\n")
    for name in ("config.local.toml", ".config.toml", ".config.local.toml"):
        (directory / name).write_text(CONFIG, encoding="utf-8", newline="\n")
    assert installer.probe(str(root)).config_files == (shared,)


def test_probe_rejects_a_local_source(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="needs a repository"):
        installer.probe("./not-a-repository")


def test_probe_rejects_a_ref_twice(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="names a ref twice"):
        installer.probe("gh:acme/lib@v1", ref="v2")


def test_probe_clones_a_git_url(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    probe = installer.probe(root.as_uri())
    assert probe.config_files[0].name == "skillsets.toml"
    assert probe.name == "repo"
    assert probe.temporary is not None
    installer._discard(probe)
    assert not probe.temporary.exists()


def test_clone_failure(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="cannot clone"):
        installer._clone(str(tmp_path / "missing"), None)
    with pytest.raises(ConfigError, match="cannot clone"):
        installer._clone(str(tmp_path / "missing"), "main")


def test_install_rejects_a_file_url_of_a_directory(tmp_path: Path) -> None:
    """A `file://` repository would render its whole catalogue as a bare `owner/repo` locator."""
    root = git_repo(tmp_path / "repo")
    target = tmp_path / "installed.toml"
    with pytest.raises(ConfigError, match="not the local path"):
        installer.install(root.as_uri(), to=target)
    assert not target.exists()


def test_probe_rejects_a_plain_directory(tmp_path: Path) -> None:
    root = tmp_path / "plain"
    root.mkdir()
    with pytest.raises(ConfigError, match="not a git checkout"):
        installer.probe(str(root))


def test_install_writes_pins_and_is_idempotent(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    target = tmp_path / "installed.toml"
    names = ("acme-lib-base", "acme-lib-layered", "acme-lib-alpha", "acme-lib-beta")
    written, written_names, changed, _ = installer.install(str(root), to=target)
    assert (written, written_names, changed) == (target, names, True)
    text = target.read_text(encoding="utf-8")
    assert f"gh:acme/lib/base@{installer.probe(str(root)).commit}" in text
    assert installer.install(str(root), to=target) == (target, names, False, False)


def test_install_round_trips(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    target = tmp_path / "installed.toml"
    installer.install(str(root), to=target, namespace="acme")
    written = load_config([target])
    assert sorted(written.skillsets) == ["acme-alpha", "acme-base", "acme-beta", "acme-layered"]


def test_install_writes_into_a_directory(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    directory = tmp_path / "conf.d"
    directory.mkdir()
    written, _, _, _ = installer.install(str(root), to=directory)
    assert written == directory / "acme-lib.toml"


def test_install_creates_a_directory_target(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    target = tmp_path / "skillsets"
    written, _, _, _ = installer.install(str(root), to=target)
    assert written == target / "acme-lib.toml"
    assert written.is_file()


def test_install_selects_one_skillset(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    _, names, _, _ = installer.install(str(root), to=tmp_path / "x.toml", skillset="beta")
    assert names == ("acme-lib-base", "acme-lib-layered", "acme-lib-beta")


def test_install_appends_a_second_skillset(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    target = tmp_path / "installed.toml"
    installer.install(str(root), to=target, skillset="alpha")
    first = target.read_text(encoding="utf-8")
    assert installer.install(str(root), to=target, skillset="beta") == (
        target,
        ("acme-lib-base", "acme-lib-layered", "acme-lib-beta"),
        True,
        False,
    )
    text = target.read_text(encoding="utf-8")
    assert text.startswith(first)
    assert '[skillsets."acme-lib-alpha"]' in text
    assert '[skillsets."acme-lib-beta"]' in text
    assert set(load_config([target]).skillsets) == {"acme-lib-base", "acme-lib-layered", "acme-lib-alpha", "acme-lib-beta"}


def test_install_keeps_a_hand_edit_to_a_table_it_did_not_change(tmp_path: Path) -> None:
    """A retitled table is an edit to keep, not a different definition."""
    root = git_repo(tmp_path / "repo")
    target = tmp_path / "installed.toml"
    names = ("acme-lib-base", "acme-lib-layered", "acme-lib-alpha", "acme-lib-beta")
    installer.install(str(root), to=target)
    text = target.read_text(encoding="utf-8")
    edited = text.replace('title = "Beta Writer"', 'title = "Hand written"')
    assert edited != text
    target.write_text(edited, encoding="utf-8", newline="\n")
    assert installer.install(str(root), to=target) == (target, names, False, False)
    assert 'title = "Hand written"' in target.read_text(encoding="utf-8")


def test_install_refuses_a_same_named_skillset_from_another_repository(tmp_path: Path) -> None:
    """Two repositories writing the same name into one file must not silently lose one."""
    target = tmp_path / "installed.toml"
    lib = git_repo(tmp_path / "lib", config=SAME_NAME)
    tools = git_repo(tmp_path / "tools", config=SAME_NAME, remote="https://github.com/acme/tools.git")
    installer.install(str(lib), to=target, namespace="shared")
    with pytest.raises(ConfigError, match="already declares skillset 'shared-all'"):
        installer.install(str(tools), to=target, namespace="shared")
    assert target.read_text(encoding="utf-8").count('[skillsets."shared-all"]') == 1
    # A namespace is the documented way to keep both.
    assert installer.install(str(tools), to=target, namespace="tools") == (target, ("tools-all",), True, False)
    assert set(load_config([target]).skillsets) == {"shared-all", "tools-all"}


def test_install_from_another_repository_does_not_collide_by_default(tmp_path: Path) -> None:
    """The repository prefix is what keeps two catalogues apart without a namespace."""
    root = git_repo(tmp_path / "repo")
    target = tmp_path / "installed.toml"
    installer.install(str(root), to=target)
    other = git_repo(tmp_path / "second", remote="https://github.com/acme/second.git")
    _, names, changed, _ = installer.install(str(other), to=target)
    assert names == ("acme-second-base", "acme-second-layered", "acme-second-alpha", "acme-second-beta")
    assert changed
    assert len(load_config([target]).skillsets) == 8


def test_install_allows_the_same_repository_to_append_again(tmp_path: Path) -> None:
    """Re-running install for one repository stays idempotent; only a foreign owner is refused."""
    root = git_repo(tmp_path / "repo")
    target = tmp_path / "installed.toml"
    names = ("acme-lib-base", "acme-lib-layered", "acme-lib-alpha", "acme-lib-beta")
    installer.install(str(root), to=target)
    assert installer.install(str(root), to=target) == (target, names, False, False)
    assert installer.install(str(root), to=target, skillset="alpha") == (target, ("acme-lib-base", "acme-lib-alpha"), False, False)


def test_install_force_rewrites_a_marked_file(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    target = tmp_path / "installed.toml"
    installer.install(str(root), to=target)
    _, names, changed, _ = installer.install(str(root), to=target, skillset="beta", force=True)
    text = target.read_text(encoding="utf-8")
    assert changed
    assert names == ("acme-lib-base", "acme-lib-layered", "acme-lib-beta")
    assert '[skillsets."acme-lib-alpha"]' not in text
    assert '[skillsets."acme-lib-base"]' in text


def test_install_rejects_broken_toml_in_a_marked_file(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    target = tmp_path / "installed.toml"
    target.write_text(f"{installer.MARKER} from acme/lib@abc123.\n[skillsets\n", encoding="utf-8", newline="\n")
    with pytest.raises(ConfigError, match="not valid TOML"):
        installer.install(str(root), to=target)


def test_install_refuses_a_foreign_file(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    target = tmp_path / "foreign.toml"
    target.write_text("# mine\n", encoding="utf-8", newline="\n")
    with pytest.raises(ConfigError, match="not installed by skillsets-mcp"):
        installer.install(str(root), to=target)
    _, _, changed, _ = installer.install(str(root), to=target, force=True)
    assert changed


def test_install_uses_the_default_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    root = git_repo(tmp_path / "repo")
    written, _, _, _ = installer.install(str(root))
    assert written == tmp_path / ".config" / "skillsets" / "conf.d" / "acme-lib.toml"


def test_install_repins_after_the_checkout_moved(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    target = tmp_path / "installed.toml"
    installer.install(str(root), to=target, skillset="alpha")
    first = installer.probe(str(root)).commit
    before = target.read_text(encoding="utf-8")
    (root / "skills" / "alpha" / "SKILL.md").write_text("---\nname: alpha\ndescription: Edited.\n---\n", encoding="utf-8", newline="\n")
    repo = porcelain.Repo(str(root))
    porcelain.add(repo, paths=["skills/alpha/SKILL.md"])
    commit(repo)
    second = installer.probe(str(root)).commit
    assert first != second
    result = installer.install(str(root), to=target, skillset="alpha")
    assert result == (target, ("acme-lib-base", "acme-lib-alpha"), True, True)
    after = target.read_text(encoding="utf-8")
    assert f"gh:acme/lib/base@{first}" in before
    assert f"gh:acme/lib/base@{second}" in after
    assert f"gh:acme/lib/base@{first}" not in after


def test_install_repins_only_the_sources_the_selected_skillset_names(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    target = tmp_path / "installed.toml"
    installer.install(str(root), to=target, skillset="alpha")
    assert installer.install(str(root), to=target, skillset="beta") == (
        target,
        ("acme-lib-base", "acme-lib-layered", "acme-lib-beta"),
        True,
        False,
    )
    (root / "skills" / "alpha" / "SKILL.md").write_text("---\nname: alpha\ndescription: Edited.\n---\n", encoding="utf-8", newline="\n")
    repo = porcelain.Repo(str(root))
    porcelain.add(repo, paths=["skills/alpha/SKILL.md"])
    commit(repo)
    second = installer.probe(str(root)).commit
    before = target.read_text(encoding="utf-8")
    edited = before.replace('title = "Beta Writer"', 'title = "Beta Writer, locally titled"')
    target.write_text(edited, encoding="utf-8", newline="\n")
    assert installer.install(str(root), to=target, skillset="alpha") == (target, ("acme-lib-base", "acme-lib-alpha"), True, True)
    after = target.read_text(encoding="utf-8")
    assert "Beta Writer, locally titled" in after
    assert "gitlab.example/tools/skills" in after
    assert f"gh:acme/lib/base@{second}" in after


def test_repin_keeps_a_pin_the_fresh_render_does_not_name() -> None:
    existing = f'{installer.MARKER} from acme/lib@aaa.\n\n[skillsets.x]\nsources = ["other/lib/skills@bbb"]\n'
    fresh = f'{installer.MARKER} from acme/lib@ccc.\n\n[skillsets.y]\nsources = ["gh:acme/lib@ddd"]\n'
    text, moved = installer._repin(existing, fresh)
    assert not moved
    assert installer._pins(text) == (("other/lib/skills", "bbb"),)
    assert text.startswith(f"{installer.MARKER} from acme/lib@ccc.")


def test_install_reports_an_unchanged_reinstall_as_unchanged(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    target = tmp_path / "installed.toml"
    installer.install(str(root), to=target, skillset="alpha")
    assert installer.install(str(root), to=target, skillset="alpha") == (target, ("acme-lib-base", "acme-lib-alpha"), False, False)


def test_install_adds_a_namespaced_skillset_next_to_an_unprefixed_one(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    target = tmp_path / "installed.toml"
    installer.install(str(root), to=target, skillset="alpha")
    assert installer.install(str(root), to=target, skillset="alpha", namespace="acme") == (
        target,
        ("acme-base", "acme-alpha"),
        True,
        False,
    )
    text = target.read_text(encoding="utf-8")
    assert '[skillsets."acme-lib-alpha"]' in text
    assert '[skillsets."acme-alpha"]' in text
    assert set(load_config([target]).skillsets) == {"acme-lib-base", "acme-lib-alpha", "acme-base", "acme-alpha"}


def test_owner_reads_every_header_shape(tmp_path: Path) -> None:
    probe = probe_of(tmp_path)
    for pinned in ("abc123", "v1", None):
        header = installer._header(probe, pinned, mode="tag" if pinned else "none")
        assert installer._owner("\n".join(header)) == "acme/lib", pinned
    assert installer._owner(f"{installer.MARKER}.\n") is None
    # A local checkout without a remote is labelled by its directory name, which may
    # contain spaces — the label must run to the pin, not stop at the first blank.
    assert installer._owner(f"{installer.MARKER} from my repo@abc123.\n") == "my repo"


def test_install_refuses_a_same_owner_table_whose_definition_diverged(tmp_path: Path) -> None:
    """The skip in `_merged` is only safe while the table still says what the repo says.

    A skillset edited in the installed file — here one whose source moved elsewhere —
    would otherwise be kept while the header keeps claiming the new pin, so `install`
    would exit 0 over a configuration it did not write and cannot vouch for.
    """
    root = git_repo(tmp_path / "repo")
    target = tmp_path / "installed.toml"
    installer.install(str(root), to=target, skillset="alpha")
    text = target.read_text(encoding="utf-8")
    before = text.replace('"gh:acme/lib/base@', '"acme/lib/skills/moved@')
    assert before != text
    target.write_text(before, encoding="utf-8", newline="\n")
    with pytest.raises(ConfigError, match="with different sources"):
        installer.install(str(root), to=target, skillset="alpha")
    assert target.read_text(encoding="utf-8") == before


def test_install_keeps_a_hand_commented_table_it_did_not_change(tmp_path: Path) -> None:
    """A comment or a reflow is a hand edit to preserve, not a different definition."""
    root = git_repo(tmp_path / "repo")
    target = tmp_path / "installed.toml"
    installer.install(str(root), to=target, skillset="alpha")
    text = target.read_text(encoding="utf-8")
    commented = text.replace('\n[skillsets."acme-lib-base"]', '\n# the base set\n[skillsets."acme-lib-base"]')
    assert commented != text
    target.write_text(commented, encoding="utf-8", newline="\n")
    assert installer.install(str(root), to=target, skillset="alpha") == (target, ("acme-lib-base", "acme-lib-alpha"), False, False)
    assert "# the base set" in target.read_text(encoding="utf-8")


def test_install_refuses_a_same_owner_table_whose_include_list_diverged(tmp_path: Path) -> None:
    """`include = [...]` is part of a skillset's identity too: a different composition is a different skillset."""
    root = git_repo(tmp_path / "repo")
    target = tmp_path / "installed.toml"
    installer.install(str(root), to=target)
    text = target.read_text(encoding="utf-8")
    before = text.replace('include = ["acme-lib-base"]', "include = []")
    assert before != text
    target.write_text(before, encoding="utf-8", newline="\n")
    with pytest.raises(ConfigError, match="with different sources"):
        installer.install(str(root), to=target)


def test_without_pin_agrees_with_the_source_parser() -> None:
    """`_diverged` compares locators, so stripping a pin must be the parser's own rule."""
    for locator in (
        "gh:acme/lib/base@v1",
        "acme/lib/home/me@host",
        "gh:acme/lib/base",
        "https://gitlab.example/tools/skills@main",
        "git@github.com:acme/lib.git",
    ):
        assert installer._without_pin(locator) == sources._split_ref(locator)[0], locator


def test_install_collides_with_a_headerless_marked_file(tmp_path: Path) -> None:
    root = git_repo(tmp_path / "repo")
    target = tmp_path / "installed.toml"
    installer.install(str(root), to=target)
    lines = target.read_text(encoding="utf-8").splitlines()
    lines[0] = f"{installer.MARKER}."
    target.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    with pytest.raises(ConfigError, match="does not name the repository it came from and already declares skillset"):
        installer.install(str(root), to=target)


def test_install_discards_its_clone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A URL probe owns a temporary checkout, and `install` removes it again."""
    root = git_repo(tmp_path / "repo")
    clones: list[Path] = []

    def clone(url: str, target: Path, ref: str | None = None) -> None:
        clones.append(target.parent)
        shutil.copytree(root, target)

    monkeypatch.setattr(installer.git, "clone", clone)
    installer.install("https://github.com/acme/lib.git", to=tmp_path / "installed.toml")
    assert clones
    assert not clones[0].exists()


def test_probe_discards_a_clone_it_cannot_load(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = git_repo_without_config(tmp_path / "repo")
    clones: list[Path] = []
    original = installer._clone

    def clone(url: str, ref: str | None) -> Path:
        cloned = original(url, ref)
        clones.append(cloned.parent)
        return cloned

    monkeypatch.setattr(installer, "_clone", clone)
    with pytest.raises(ConfigError, match="does not advertise"):
        installer.probe(root.as_uri())
    assert clones
    assert not clones[0].exists()


def test_remove_retries_a_read_only_pack_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Git pack files are read-only, so Windows refuses to delete them until the bit is cleared."""
    doomed = tmp_path / "checkout" / ".git" / "pack.idx"
    doomed.parent.mkdir(parents=True)
    doomed.write_text("pack", encoding="utf-8", newline="\n")
    chmodded: list[str] = []
    handlers: list[object] = []

    def capture(path: Path, **kwargs: object) -> None:
        handlers.append(kwargs["onexc"])

    def chmod(target: str, mode: int) -> None:
        chmodded.append(target)

    monkeypatch.setattr(installer.shutil, "rmtree", capture)
    monkeypatch.setattr(installer.os, "chmod", chmod)
    installer._remove(tmp_path / "checkout")
    assert len(handlers) == 1
    handler = handlers[0]
    assert callable(handler)
    handler(os.remove, str(doomed), None)
    assert chmodded == [str(doomed)]
    assert not doomed.exists()


def test_remove_leaves_a_missing_checkout_alone(tmp_path: Path) -> None:
    """Cleanup runs twice on the error path; a second call must not raise."""
    installer._remove(tmp_path / "never-created")


def test_installable_refuses_what_install_would(tmp_path: Path) -> None:
    """`--list` must not advertise a repository `install` would reject."""
    text = CONFIG.replace('"gh:acme/lib/base"', '"../outside"')
    probe = probe_of(tmp_path, text)
    with pytest.raises(ConfigError, match="outside the repository"):
        installer.installable(probe)
    with pytest.raises(ConfigError, match="outside the repository"):
        installer.describe(probe, cache_root=tmp_path / "cache")


def test_describe_counts_and_reports_unresolved(tmp_path: Path) -> None:
    probe = probe_of(tmp_path)
    lines = installer.describe(probe, cache_root=tmp_path / "cache")
    alpha = next(line for line in lines if line.startswith("alpha — Alpha Writer"))
    assert "(2 skillset(s), source 'gh:acme/lib/base' is not synced" in alpha
    local = probe_of(tmp_path, CONFIG.replace('"gh:acme/lib/base"', '"skills"'))
    skill = local.root / "skills" / "alpha"
    skill.mkdir(parents=True, exist_ok=True)
    (skill / "SKILL.md").write_text("---\nname: alpha\ndescription: A test skill.\n---\n\n# alpha\n", encoding="utf-8", newline="\n")
    assert "1 skills" in installer.describe(local, cache_root=tmp_path / "cache")[0]


def declared(probe: installer.Probe) -> tuple[Skillset, ...]:
    """Every skillset the probe's configuration declares, in declaration order."""
    return tuple(probe.config.skillsets.values())


def round_trip(tmp_path: Path, probe: installer.Probe, selected: tuple[Skillset, ...], *, namespace: str | None = None) -> Config:
    """Render, write, and re-read — the contract every install fixture must keep."""
    text = installer.render(probe, selected, pin="commit", namespace=namespace)
    written = tmp_path / f"installed-{namespace or 'plain'}.toml"
    written.write_text(text, encoding="utf-8", newline="\n")
    return load_config([written])


def git_repo_without_config(root: Path, *, remote: str = "https://github.com/acme/lib.git") -> Path:
    """A repository that advertises no skillsets configuration at all."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "README.md").write_text("# demo\n", encoding="utf-8", newline="\n")
    repo = porcelain.init(str(root))
    porcelain.add(repo, paths=["README.md"])
    commit(repo)
    configure_origin(repo, remote)
    return root


def git_repo(root: Path, *, remote: str | None = "https://github.com/acme/lib.git", config: str = CONFIG) -> Path:
    """Turn 'root' into a git repository with one commit."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "skills" / "alpha").mkdir(parents=True, exist_ok=True)
    (root / "skills" / "alpha" / "SKILL.md").write_text(
        "---\nname: alpha\ndescription: A test skill.\n---\n\n# alpha\n",
        encoding="utf-8",
        newline="\n",
    )
    (root / "skillsets.toml").write_text(config, encoding="utf-8", newline="\n")
    repo = porcelain.init(str(root))
    porcelain.add(repo, paths=["skills/alpha/SKILL.md", "skillsets.toml"])
    commit(repo)
    if remote is not None:
        configure_origin(repo, remote)
    return root


def configure_origin(repo: porcelain.Repo, remote: str) -> None:
    config = repo.get_config()
    config.set((b"remote", b"origin"), b"url", remote.encode())
    config.write_to_path()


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


def commit(repo: porcelain.Repo) -> None:
    porcelain.commit(
        repo,
        message=b"initial",
        author=b"Test <test@example.com>",
        committer=b"Test <test@example.com>",
    )
