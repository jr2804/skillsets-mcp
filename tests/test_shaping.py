"""Tests for source shaping: omit, patches and frontmatter overrides."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from skillsets_mcp import install as installer
from skillsets_mcp import manage, shaping
from skillsets_mcp import sync as sync_module
from skillsets_mcp.catalog import discover_skills
from skillsets_mcp.cli.app import app
from skillsets_mcp.config import load_config
from skillsets_mcp.errors import CatalogError, ConfigError
from skillsets_mcp.sources import LocalSource, has_shaping, omit_matches, parse_source
from skillsets_mcp.validate import validate

WRITE = Callable[..., Path]


def test_shaping_fields_and_has_shaping() -> None:
    source = local(
        Path("/repo"),
        omit=["references/**"],
        frontmatter={"description": "Override", "nested": {"a": 1}},
        frontmatter_remove=["extra"],
        patches=["fix.diff"],
    )
    assert has_shaping(source)
    assert source.omit == ("references/**",)
    assert source.frontmatter == {"description": "Override", "nested": {"a": 1}}
    assert source.frontmatter_remove == ("extra",)
    assert source.patches == ("fix.diff",)
    assert not has_shaping(parse_source("./x", where="conf"))


@pytest.mark.parametrize("pattern", ["/abs", r"a\b", r"C:\x", "../x", "./x", "a//b", "SKILL.md", "**/SKILL.md"])
def test_invalid_omit_patterns_are_refused(pattern: str) -> None:
    with pytest.raises(ConfigError, match="omit pattern"):
        parse_source({"path": "./x", "omit": pattern}, where="conf")


@pytest.mark.parametrize("value", ["text", ["x"], {"": "value"}, {"  ": "value"}])
def test_invalid_frontmatter_tables_are_refused(value: object) -> None:
    with pytest.raises(ConfigError, match="'frontmatter' must be a table with non-empty keys"):
        parse_source({"path": "./x", "frontmatter": value}, where="conf")


@pytest.mark.parametrize(
    ("relative", "pattern", "expected"),
    [
        ("a.md", "*.md", True),
        ("sub/a.md", "*.md", False),
        ("a.md", "**/*.md", True),
        ("sub/a.md", "**/*.md", True),
        ("a/b/c", "**", True),
        ("a/b/c", "a/**/c", True),
        ("file[1].md", "file[1].md", True),
        ("a/b", "*", False),
    ],
)
def test_omit_matches(relative: str, pattern: str, expected: bool) -> None:
    assert omit_matches(relative, pattern) is expected


def test_omit_patches_and_cache(tmp_path: Path, make_skill: WRITE) -> None:
    folder = make_skill(
        "root/alpha",
        files={"references/old.md": "Old.\n", "a.tmp": "Temp.\n", "deep/keep.txt": "Keep.\n", "deep/a.tmp": "Temp.\n"},
    )
    root = tmp_path / "root"
    cache = tmp_path / "cache"
    source = local(root, omit=["references/**", "**/*.tmp"])

    first = shaping.shape_skills(source, root, [folder], cache_root=cache, base=tmp_path)
    assert len(first) == 1
    shaped = first[0]
    assert not (shaped / "references").exists()
    assert not (shaped / "a.tmp").exists()
    assert not (shaped / "deep" / "a.tmp").exists()
    assert (shaped / "deep" / "keep.txt").read_text(encoding="utf-8") == "Keep.\n"
    assert (folder / "references" / "old.md").is_file()

    second = shaping.shape_skills(source, root, [folder], cache_root=cache, base=tmp_path)
    assert second == first


def test_omit_without_a_match_is_refused(tmp_path: Path, make_skill: WRITE) -> None:
    folder = make_skill("root/alpha")
    root = tmp_path / "root"
    source = local(root, omit=["references/**"])
    with pytest.raises(CatalogError, match="omit pattern 'references/\\*\\*' matched no files"):
        shaping.shape_skills(source, root, [folder], cache_root=tmp_path / "cache", base=tmp_path)


def test_patch_applies_changes_creates_and_deletes(tmp_path: Path, make_skill: WRITE) -> None:
    folder = make_skill(
        "root/alpha",
        files={"notes.txt": "first\nsecond\nthird\n", "references/old.md": "old\n"},
    )
    patch = write_patch(
        tmp_path / "patches" / "fix.diff",
        """\
diff --git a/notes.txt b/notes.txt
--- a/notes.txt
+++ b/notes.txt
@@ -1,3 +1,3 @@
 first
-second
+SECOND
 third
--- /dev/null
+++ b/extra/new.md
@@ -0,0 +1,2 @@
+hello
+world
--- a/references/old.md
+++ /dev/null
@@ -1,1 +0,0 @@
-old
""",
    )
    source = local(tmp_path / "root", patches=[str(patch)])
    shaped = shaping.shape_skills(source, tmp_path / "root", [folder], cache_root=tmp_path / "cache", base=tmp_path)[0]

    assert (shaped / "notes.txt").read_text(encoding="utf-8") == "first\nSECOND\nthird\n"
    assert (shaped / "extra" / "new.md").read_text(encoding="utf-8") == "hello\nworld\n"
    assert not (shaped / "references").exists()
    assert (folder / "notes.txt").read_text(encoding="utf-8") == "first\nsecond\nthird\n"


def test_patch_preserves_crlf_and_no_newline(tmp_path: Path, make_skill: WRITE) -> None:
    folder = make_skill(
        "root/alpha",
        files={"crlf.txt": "one\r\ntwo\r\nthree\r\n", "last.txt": "old", "gained.txt": "old"},
    )
    write_patch(
        tmp_path / "fix.diff",
        "--- a/crlf.txt\n+++ b/crlf.txt\n@@ -1,3 +1,4 @@\n one\n-two\n+TWO\n+inserted\n three\n"
        "--- a/last.txt\n+++ b/last.txt\n@@ -1,1 +1,1 @@\n-old\n+new\n\\ No newline at end of file\n"
        "--- a/gained.txt\n+++ b/gained.txt\n@@ -1,1 +1,1 @@\n-old\n\\ No newline at end of file\n+new\n",
    )
    source = local(tmp_path / "root", patches=["fix.diff"])
    shaped = shaping.shape_skills(source, tmp_path / "root", [folder], cache_root=tmp_path / "cache", base=tmp_path)[0]

    assert (shaped / "crlf.txt").read_bytes() == b"one\r\nTWO\r\ninserted\r\nthree\r\n"
    assert (shaped / "last.txt").read_bytes() == b"new"
    assert (shaped / "gained.txt").read_bytes() == b"new\n"


def test_patch_offsets_multiple_hunks_and_blank_context(tmp_path: Path, make_skill: WRITE) -> None:
    folder = make_skill("root/alpha", files={"notes.txt": "a\nb\nc\n", "blanks.txt": "x\n\n"})
    write_patch(
        tmp_path / "fix.diff",
        "--- a/notes.txt\n+++ b/notes.txt\n@@ -1,1 +1,2 @@\n a\n+inserted\n@@ -3,1 +3,1 @@\n-c\n+C\n"
        "--- a/blanks.txt\n+++ b/blanks.txt\n@@ -1,2 +1,2 @@\n-x\n\n+z\n",
    )
    source = local(tmp_path / "root", patches=["fix.diff"])
    shaped = shaping.shape_skills(source, tmp_path / "root", [folder], cache_root=tmp_path / "cache", base=tmp_path)[0]

    assert (shaped / "notes.txt").read_text(encoding="utf-8") == "a\ninserted\nb\nC\n"
    assert (shaped / "blanks.txt").read_text(encoding="utf-8") == "\nz\n"


def test_patch_scan_finds_a_unique_offset_match(tmp_path: Path, make_skill: WRITE) -> None:
    folder = make_skill("root/alpha", files={"notes.txt": "x\ny\nz\n"})
    write_patch(tmp_path / "fix.diff", "--- a/notes.txt\n+++ b/notes.txt\n@@ -5,1 +5,1 @@\n-y\n+Y\n")
    source = local(tmp_path / "root", patches=["fix.diff"])
    shaped = shaping.shape_skills(source, tmp_path / "root", [folder], cache_root=tmp_path / "cache", base=tmp_path)[0]
    assert (shaped / "notes.txt").read_text(encoding="utf-8") == "x\nY\nz\n"


def test_patch_ambiguity_and_missing_match_are_refused(tmp_path: Path, make_skill: WRITE) -> None:
    folder = make_skill("root/alpha", files={"notes.txt": "a\na\n"})
    source = local(tmp_path / "root", patches=["ambiguous.diff"])
    write_patch(tmp_path / "ambiguous.diff", "--- a/notes.txt\n+++ b/notes.txt\n@@ -5,1 +5,1 @@\n-a\n+b\n")
    with pytest.raises(CatalogError, match="matches more than one location"):
        shaping.shape_skills(source, tmp_path / "root", [folder], cache_root=tmp_path / "cache", base=tmp_path)

    source = local(tmp_path / "root", patches=["missing.diff"])
    write_patch(tmp_path / "missing.diff", "--- a/notes.txt\n+++ b/notes.txt\n@@ -1,1 +1,1 @@\n-q\n+r\n")
    with pytest.raises(CatalogError, match="does not apply"):
        shaping.shape_skills(source, tmp_path / "root", [folder], cache_root=tmp_path / "cache", base=tmp_path)


def test_patch_insertion_position_is_checked(tmp_path: Path, make_skill: WRITE) -> None:
    folder = make_skill("root/alpha")
    write_patch(tmp_path / "fix.diff", "--- /dev/null\n+++ b/new.txt\n@@ -9,0 +9,1 @@\n+x\n")
    source = local(tmp_path / "root", patches=["fix.diff"])
    with pytest.raises(CatalogError, match="does not apply"):
        shaping.shape_skills(source, tmp_path / "root", [folder], cache_root=tmp_path / "cache", base=tmp_path)


def test_patch_file_errors(tmp_path: Path, make_skill: WRITE) -> None:
    folder = make_skill("root/alpha")
    source = local(tmp_path / "root", patches=["missing.diff"])
    with pytest.raises(CatalogError, match="does not exist"):
        shaping.shape_skills(source, tmp_path / "root", [folder], cache_root=tmp_path / "cache", base=tmp_path)

    bad = tmp_path / "bad.diff"
    bad.write_bytes(b"\xff\xfe")
    source = local(tmp_path / "root", patches=[str(bad)])
    with pytest.raises(CatalogError, match="is not UTF-8 text"):
        shaping.shape_skills(source, tmp_path / "root", [folder], cache_root=tmp_path / "cache", base=tmp_path)


def test_patch_target_errors(tmp_path: Path, make_skill: WRITE) -> None:
    folder = make_skill("root/alpha", files={"plain.txt": "text\n"})
    patch = write_patch(tmp_path / "fix.diff", "--- /dev/null\n+++ b/SKILL.md\n@@ -0,0 +1,1 @@\n+x\n")
    source = local(tmp_path / "root", patches=[str(patch)])
    with pytest.raises(CatalogError, match="already exists"):
        shaping.shape_skills(source, tmp_path / "root", [folder], cache_root=tmp_path / "cache", base=tmp_path)

    patch = write_patch(tmp_path / "fix.diff", "--- a/missing.txt\n+++ b/missing.txt\n@@ -1,1 +1,1 @@\n-a\n+b\n")
    source = local(tmp_path / "root", patches=[str(patch)])
    with pytest.raises(CatalogError, match="does not exist"):
        shaping.shape_skills(source, tmp_path / "root", [folder], cache_root=tmp_path / "cache", base=tmp_path)

    (folder / "bin.txt").write_bytes(b"\xff\xfe")
    patch = write_patch(tmp_path / "fix.diff", "--- a/bin.txt\n+++ b/bin.txt\n@@ -1,1 +1,1 @@\n-a\n+b\n")
    source = local(tmp_path / "root", patches=[str(patch)])
    with pytest.raises(CatalogError, match="is not UTF-8 text"):
        shaping.shape_skills(source, tmp_path / "root", [folder], cache_root=tmp_path / "cache", base=tmp_path)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("Binary files a/x and b/x differ\n", "binary patches are not supported"),
        ("--- a/x\n", "missing \\+\\+\\+ header"),
        ("--- a/x\n+++ b/y\n", "renaming"),
        ("--- /dev/null\n+++ /dev/null\n", "both target headers are /dev/null"),
        ("--- a/x\n+++ b/x\n", "has no hunks"),
        ("hello\n", "contains no unified diff"),
        ("--- /abs\n+++ b/x\n", "invalid target path"),
        ("--- a/x\n+++ b/x\n@@ nope\n", "invalid hunk header"),
        ("--- a/x\n+++ b/x\n@@ -1,2 +1,2 @@\n-a\n", "truncated"),
        ("--- a/x\n+++ b/x\n@@ -1,1 +1,1 @@\nXbad\n", "malformed hunk"),
        ("--- a/x\n+++ b/x\n@@ -1,1 +1,1 @@\n-a\n-b\n", "line counts do not match"),
        ("--- a/x\n+++ b/x\n@@ -1,1 +1,1 @@\n\\ No newline at end of file\n", "no-newline marker has no line"),
    ],
)
def test_patch_parser_errors(tmp_path: Path, text: str, message: str) -> None:
    source = local(tmp_path)
    with pytest.raises(CatalogError, match=message):
        shaping._parse_patch(source, "p.diff", text)


@pytest.mark.parametrize("target", ["", "/abs", r"a\b", r"C:\x", "a/../b", "a//b", "./a"])
def test_invalid_patch_targets(tmp_path: Path, target: str) -> None:
    source = local(tmp_path)
    with pytest.raises(CatalogError, match="invalid target path"):
        shaping._parse_patch(source, "p.diff", f"--- {target}\n+++ b/x\n@@ -1,1 +1,1 @@\n-a\n+b\n")


def test_frontmatter_overrides_and_removals(tmp_path: Path, make_skill: WRITE) -> None:
    folder = make_skill("root/alpha")
    (folder / "SKILL.md").write_text(
        "---\nname: alpha\ndescription: Original.\nextra: remove me\ntags: [one]\nnested:\n  keep: 1\n  change: 0\n---\n\nBody.\n",
        encoding="utf-8",
        newline="\n",
    )
    source = local(
        tmp_path / "root",
        frontmatter={"description": "Overridden.", "tags": {"x": 1}, "nested": {"change": 2, "new": {"deep": True}}},
        frontmatter_remove=["extra", "absent"],
    )
    shaped = shaping.shape_skills(source, tmp_path / "root", [folder], cache_root=tmp_path / "cache", base=tmp_path)[0]
    text = (shaped / "SKILL.md").read_text(encoding="utf-8")
    match = shaping._FRONTMATTER.match(text)
    assert match is not None
    data = yaml.safe_load(match.group(1))
    assert data == {
        "name": "alpha",
        "description": "Overridden.",
        "tags": {"x": 1},
        "nested": {"keep": 1, "change": 2, "new": {"deep": True}},
    }
    assert text.endswith("Body.\n")
    assert (folder / "SKILL.md").read_text(encoding="utf-8").startswith("---\nname: alpha\ndescription: Original.")


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("# No frontmatter.\n", "has no YAML frontmatter to reshape"),
        ("---\nname: [\n---\n", "invalid YAML frontmatter"),
        ("---\n- one\n---\n", "frontmatter is not a mapping"),
    ],
)
def test_frontmatter_errors(tmp_path: Path, make_skill: WRITE, content: str, message: str) -> None:
    folder = make_skill("root/alpha")
    (folder / "SKILL.md").write_text(content, encoding="utf-8", newline="\n")
    source = local(tmp_path / "root", frontmatter={"description": "X."})
    with pytest.raises(CatalogError, match=message):
        shaping.shape_skills(source, tmp_path / "root", [folder], cache_root=tmp_path / "cache", base=tmp_path)


def test_discover_skills_shapes_with_and_without_a_cache(tmp_path: Path, make_skill: WRITE) -> None:
    folder = make_skill("root/alpha")
    root = tmp_path / "root"
    (folder / "references").mkdir()
    (folder / "references" / "old.md").write_text("Old.\n", encoding="utf-8")
    source = local(root, omit=["references/old.md"], frontmatter={"description": "Shaped."})

    uncached = discover_skills(root, source=source, cache_root=None, base=tmp_path)
    assert [skill.name for skill in uncached] == ["alpha"]
    assert uncached[0].description == "Shaped."

    cache = tmp_path / "cache"
    cached = discover_skills(root, source=source, cache_root=cache, base=tmp_path)
    assert [skill.name for skill in cached] == ["alpha"]
    assert (cache / "derived").is_dir()


def test_discover_skills_wraps_a_shaped_skill_error(tmp_path: Path, make_skill: WRITE) -> None:
    root = tmp_path / "root"
    make_skill("root/alpha")
    source = local(root, frontmatter_remove=["description"])
    with pytest.raises(CatalogError, match="skill 'alpha'"):
        discover_skills(root, source=source, cache_root=tmp_path / "cache", base=tmp_path)


def local(root: Path, **options: Any) -> LocalSource:
    source = parse_source({"path": str(root), **options}, where="conf")
    assert isinstance(source, LocalSource)
    return source


def test_validate_accepts_a_patch_inside_the_repository(tmp_path: Path, make_skill: WRITE, fake_home: Path) -> None:
    root = tmp_path / "repo"
    make_skill("repo/skills/one")
    write_patch(root / "patches" / "fix.diff", "--- /dev/null\n+++ b/new.txt\n@@ -0,0 +1,1 @@\n+x\n")
    config = root / "skillsets.toml"
    config.write_text(
        '[skillsets.base]\nsources = [{ path = "./skills", patches = "patches/fix.diff" }]\n',
        encoding="utf-8",
        newline="\n",
    )
    report = validate(load_config([config]), ["base"], root=root, home=fake_home)
    assert report.ok
    assert report.counts == {"base": 1}


def test_validate_refuses_a_patch_outside_the_repository(tmp_path: Path, make_skill: WRITE, fake_home: Path) -> None:
    root = tmp_path / "repo"
    make_skill("repo/skills/one")
    write_patch(tmp_path / "outside.diff", "--- /dev/null\n+++ b/new.txt\n@@ -0,0 +1,1 @@\n+x\n")
    config = root / "skillsets.toml"
    config.write_text(
        '[skillsets.base]\nsources = [{ path = "./skills", patches = "../outside.diff" }]\n',
        encoding="utf-8",
        newline="\n",
    )
    report = validate(load_config([config]), ["base"], root=root, home=fake_home)
    assert not report.ok
    assert "patch '../outside.diff' is outside" in report.findings[0].message
    assert report.reports["base"][0].skipped == f"outside {root}"


def test_validate_accepts_a_relative_patch_from_the_declaring_file(tmp_path: Path, make_skill: WRITE, fake_home: Path) -> None:
    root = tmp_path / "repo"
    make_skill("repo/skills/one")
    write_patch(root / "patches" / "fix.diff", "--- /dev/null\n+++ b/new.txt\n@@ -0,0 +1,1 @@\n+x\n")
    layer = root / "skillsets"
    layer.mkdir()
    config = layer / "base.toml"
    config.write_text(
        '[skillsets.base]\nsources = [{ path = "../skills", patches = "../patches/fix.diff" }]\n',
        encoding="utf-8",
        newline="\n",
    )
    report = validate(load_config([config]), ["base"], root=root, home=fake_home)
    assert report.ok


def write_patch(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def test_manage_shaping_source_spec_and_frontmatter_values() -> None:
    spec = manage.source_spec(
        "./x",
        omit=["references/**"],
        frontmatter={"some key": "value", "count": 2},
        frontmatter_remove=["extra"],
        patches=["fix.diff"],
    )
    assert spec == {
        "path": "./x",
        "omit": ["references/**"],
        "frontmatter": {"some key": "value", "count": 2},
        "frontmatter_remove": ["extra"],
        "patches": ["fix.diff"],
    }
    assert manage.frontmatter_values(["description=New", "count=3", "flag=true", 'tags=["a"]', "note=hello world"]) == {
        "description": "New",
        "count": 3,
        "flag": True,
        "tags": ["a"],
        "note": "hello world",
    }
    for bad in ("missing", "=value", " = value"):
        with pytest.raises(ConfigError, match="expects KEY=VALUE"):
            manage.frontmatter_values([bad])


def test_manage_renders_quoted_frontmatter_keys(tmp_path: Path, make_skill: WRITE, fake_home: Path) -> None:
    make_skill("skills/one")
    manager = manage.Manager(tmp_path, fake_home)
    manager.create_skillset("demo", sources=["./skills/one"])
    manager.add_source("demo", manage.source_spec("./skills/one", frontmatter={"some key": "value", "when": True}))

    path = tmp_path / "skillsets.local.toml"
    text = path.read_text(encoding="utf-8")
    assert '"some key" = "value"' in text
    assert "when = true" in text
    loaded = load_config([path])
    assert len(loaded.skillsets["demo"].sources) == 2


def test_install_render_keeps_shaping_options(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    file = root / "skillsets.toml"
    file.write_text(
        "[skillsets.all]\n"
        'sources = [{ path = "https://gitlab.example/tools/skills", omit = ["references/**"], '
        'frontmatter = { description = "D", count = 3, ratio = 1.5, enabled = true, list = ["a", "b"], '
        'nested = { inner = "x" }, "quoted key" = "v", positive = inf, negative = -inf, not_a_number = nan }, '
        'frontmatter_remove = ["extra"] }]\n',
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
    rendered = installer.render(probe, tuple(probe.config.skillsets.values()), pin="commit")
    assert (
        'frontmatter = { description = "D", count = 3, ratio = 1.5, enabled = true, list = ["a", "b"], '
        'nested = { inner = "x" }, "quoted key" = "v", positive = inf, negative = -inf, not_a_number = nan }' in rendered
    )
    assert 'omit = "references/**"' in rendered
    assert 'frontmatter_remove = "extra"' in rendered

    written = tmp_path / "installed.toml"
    written.write_text(rendered, encoding="utf-8", newline="\n")
    assert load_config([written]).skillsets["acme-lib-all"].sources


def test_install_refuses_patches_and_unrenderable_frontmatter(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    file = root / "skillsets.toml"
    file.write_text(
        '[skillsets.all]\nsources = [{ path = "https://gitlab.example/tools/skills", patches = "fix.diff" }]\n',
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
    with pytest.raises(ConfigError, match="uses --patch"):
        installer.render(probe, tuple(probe.config.skillsets.values()), pin="commit")

    file.write_text(
        '[skillsets.all]\nsources = [{ path = "https://gitlab.example/tools/skills", frontmatter = { when = 2026-01-01 } }]\n',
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
    with pytest.raises(ConfigError, match="cannot render"):
        installer.render(probe, tuple(probe.config.skillsets.values()), pin="commit")


def test_sync_removes_derived_cache(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    derived = cache / "derived"
    derived.mkdir(parents=True)
    (derived / "file").write_text("x", encoding="utf-8")

    sync_module.sync_sources([], cache)

    assert not derived.exists()


def test_manage_cli_passes_shaping_options(
    tmp_path: Path, make_skill: WRITE, fake_home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:

    make_skill("one")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as info:
        app(
            [
                "create-skillset",
                "demo",
                "--source",
                "./one",
                "--omit",
                "references/**",
                "--frontmatter",
                "description=Overridden",
                "--frontmatter",
                "count=3",
                "--frontmatter-remove",
                "extra",
                "--patch",
                "patches/fix.diff",
            ]
        )
    assert info.value.code in (0, None)
    capsys.readouterr()
    text = (tmp_path / "skillsets.local.toml").read_text(encoding="utf-8")
    assert 'omit = ["references/**"]' in text
    assert 'description = "Overridden"' in text
    assert "count = 3" in text
    assert 'frontmatter_remove = ["extra"]' in text
    assert 'patches = ["patches/fix.diff"]' in text
