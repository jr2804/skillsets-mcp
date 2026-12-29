"""Tests for the MCP server surface."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from fastmcp import Client, FastMCP, Skill
from fastmcp.exceptions import ToolError
from fastmcp.skills import SkillsClientExtension
from fastmcp.skills.models import GetSkillParams, GetSkillRequest, GetSkillResult, ListSkillsParams, ListSkillsRequest, ListSkillsResult

from skillsets_mcp import declaration, manage
from skillsets_mcp.catalog import discover_skills, resolve_skillset
from skillsets_mcp.config import Skillset, load_config
from skillsets_mcp.errors import ConfigError
from skillsets_mcp.server import _as_text, build_server

WRITE = Callable[..., Path]


def test_name_and_instructions(server: FastMCP) -> None:
    assert server.name == "skillsets (test)"
    instructions = server.instructions or ""
    assert "Test Writer" in instructions
    assert "A test skillset." in instructions
    assert "2 skill(s)" in instructions


async def test_tools(server: FastMCP) -> None:
    async with Client(server) as client:
        tools = await client.list_tools()

    assert {tool.name for tool in tools} == {"list_skills", "read_skill"}


async def test_extension_lists_skills(server: FastMCP) -> None:
    async with Client(server, extensions=[SkillsClientExtension()]) as client:
        result = await client.session.send_request(ListSkillsRequest(params=ListSkillsParams()), ListSkillsResult)

    assert [str(skill.uri) for skill in result.skills] == ["skill://alpha-only/SKILL.md", "skill://shared/SKILL.md"]


async def test_extension_reads_a_skill(server: FastMCP) -> None:
    async with Client(server, extensions=[SkillsClientExtension()]) as client:
        result = await client.session.send_request(GetSkillRequest(params=GetSkillParams(uri="skill://shared/SKILL.md")), GetSkillResult)
        contents = await client.read_resource("skill://shared/SKILL.md")

    assert result.skill.frontmatter.name == "shared"
    assert {str(resource.uri) for resource in result.skill.resources} == {
        "skill://shared/SKILL.md",
        "skill://shared/references/procedures.md",
    }
    assert contents[0].text.startswith("---")


async def test_list_skills_tool(server: FastMCP) -> None:
    async with Client(server) as client:
        result = await client.call_tool("list_skills")

    assert [item["name"] for item in result.data] == ["alpha-only", "shared"]
    assert result.data[0]["description"] == "Alpha rules."


async def test_read_skill_default_and_reference(server: FastMCP) -> None:
    async with Client(server) as client:
        default = await client.call_tool("read_skill", {"name": "shared"})
        reference = await client.call_tool("read_skill", {"name": "shared", "path": "references/procedures.md"})

    assert "name: shared" in default.content[0].text
    assert reference.content[0].text == "Procedure text.\n"


async def test_read_skill_unknown_name(server: FastMCP) -> None:
    async with Client(server) as client:
        with pytest.raises(ToolError, match="unknown skill 'nope' — call list_skills"):
            await client.call_tool("read_skill", {"name": "nope"})


async def test_read_skill_unknown_path(server: FastMCP) -> None:
    async with Client(server) as client:
        with pytest.raises(ToolError, match="has no file 'missing.md'"):
            await client.call_tool("read_skill", {"name": "shared", "path": "missing.md"})


def test_an_empty_description_leaves_no_gap(make_skill: WRITE) -> None:
    root = make_skill("solo")
    skillset = Skillset(name="plain", title="Plain", description="", sources=(), path=Path("conf.toml"))
    server = build_server(skillset, discover_skills(root.parent))
    assert "The Plain skillset.\n\nThis server offers 1 skill(s)." in (server.instructions or "")


def test_an_untitled_skillset_falls_back_to_its_name(make_skill: WRITE) -> None:
    root = make_skill("solo")
    server = build_server(Skillset(name="plain", sources=()), discover_skills(root.parent))
    assert "The plain skillset." in (server.instructions or "")


def test_as_text() -> None:
    assert _as_text("text") == "text"
    assert _as_text(b"bytes") == "bytes"


async def test_manage_tools_are_offered_only_with_a_manager(managed_server: tuple[FastMCP, manage.Manager, Path]) -> None:
    server, _manager, _root = managed_server
    async with Client(server) as client:
        names = {tool.name for tool in await client.list_tools()}

    assert names == {
        "list_skills",
        "read_skill",
        "create_skillset",
        "edit_skillset",
        "delete_skillset",
        "add_source",
        "remove_source",
        "add_include",
        "remove_include",
        "refresh_skills",
    }
    assert "manage the configuration it serves" in (server.instructions or "")


async def test_a_manage_change_is_served_without_a_restart(managed_server: tuple[FastMCP, manage.Manager, Path]) -> None:
    server, _manager, _root = managed_server
    async with Client(server) as client:
        assert [item["name"] for item in (await client.call_tool("list_skills")).data] == ["shared"]

        result = await client.call_tool("add_source", {"name": "test", "source": "./extra-only"})
        assert "the server now serves 2 skill(s)" in result.data

        assert [item["name"] for item in (await client.call_tool("list_skills")).data] == ["shared", "extra-only"]
        contents = await client.read_resource("skill://extra-only/SKILL.md")
        assert contents[0].text.startswith("---")


async def test_manage_refusals_are_tool_errors(managed_server: tuple[FastMCP, manage.Manager, Path]) -> None:
    server, _manager, _root = managed_server
    async with Client(server) as client:
        with pytest.raises(ToolError, match="already has source"):
            await client.call_tool("add_source", {"name": "test", "source": "./shared"})
        with pytest.raises(ToolError, match="already exists"):
            await client.call_tool("create_skillset", {"name": "test", "sources": ["./shared"]})


async def test_refresh_reports_the_reloaded_count(managed_server: tuple[FastMCP, manage.Manager, Path]) -> None:
    server, manager, _root = managed_server
    manager.add_source("test", "./extra-only")
    async with Client(server) as client:
        result = await client.call_tool("refresh_skills")
    assert result.data == "the server now serves 2 skill(s)"


async def test_manage_without_a_reload_has_no_refresh_tool(tmp_path: Path, make_skill: WRITE, fake_home: Path) -> None:
    root = make_skill("shared", description="Common rules.")
    manager = manage.Manager(cwd=tmp_path, home=fake_home)
    manager.create_skillset("test", sources=["./shared"])
    skillset = Skillset(name="test", sources=())
    server = build_server(skillset, discover_skills(root.parent), manager=manager)

    async with Client(server) as client:
        names = {tool.name for tool in await client.list_tools()}
        result = await client.call_tool("create_skillset", {"name": "extra", "sources": ["./shared"]})

    assert "refresh_skills" not in names
    assert result.data.startswith("created skillset 'extra' in ")


async def test_a_broken_reload_is_noted_not_fatal(tmp_path: Path, make_skill: WRITE, fake_home: Path) -> None:
    root = make_skill("shared", description="Common rules.")
    manager = manage.Manager(cwd=tmp_path, home=fake_home)
    manager.create_skillset("test", sources=["./shared"])

    def broken_reload() -> list[Skill]:
        raise ConfigError("the reload is broken")

    skillset = Skillset(name="test", sources=())
    server = build_server(skillset, discover_skills(root.parent), manager=manager, reload=broken_reload)

    async with Client(server) as client:
        result = await client.call_tool("create_skillset", {"name": "extra", "sources": ["./shared"]})
        with pytest.raises(ToolError, match="the reload is broken"):
            await client.call_tool("refresh_skills")

    assert "note: the catalogue does not resolve right now" in result.data


async def test_every_manage_tool(managed_server: tuple[FastMCP, manage.Manager, Path]) -> None:
    server, _manager, _root = managed_server
    async with Client(server) as client:
        created = await client.call_tool("create_skillset", {"name": "extra", "sources": ["gh:acme/lib/skills/x", "gh:acme/lib/skills/y"]})
        assert created.data.startswith("created skillset 'extra' in ")
        edited = await client.call_tool("edit_skillset", {"name": "extra", "title": "Extra", "description": ""})
        assert edited.data.startswith("updated skillset 'extra' in ")
        unsourced = await client.call_tool("remove_source", {"name": "extra", "source": "gh:acme/lib/skills/x"})
        assert unsourced.data.startswith("updated skillset 'extra' in ")
        included = await client.call_tool("add_include", {"name": "extra", "included": "test"})
        assert included.data.startswith("updated skillset 'extra' in ")
        unin = await client.call_tool("remove_include", {"name": "extra", "included": "test"})
        assert unin.data.startswith("updated skillset 'extra' in ")
        deleted = await client.call_tool("delete_skillset", {"name": "extra"})
        assert deleted.data.startswith("deleted skillset 'extra' in ")


async def test_add_source_all_tool(managed_server: tuple[FastMCP, manage.Manager, Path], make_skill: WRITE) -> None:
    server, _manager, _root = managed_server
    make_skill("repo/skills/third-only")
    make_skill("repo/other/fourth-only")
    async with Client(server) as client:
        result = await client.call_tool("add_source", {"name": "test", "source": "./repo", "all_": True})
        assert result.data.startswith("updated skillset 'test' in ")
        listed = await client.call_tool("list_skills")
    names = [item["name"] for item in listed.data]
    assert "third-only" in names
    assert "fourth-only" in names


async def test_manage_dry_run_previews_without_writing(managed_server: tuple[FastMCP, manage.Manager, Path], make_skill: WRITE) -> None:
    server, manager, root = managed_server
    make_skill("third-only")
    manager.create_skillset("base", sources=["./extra-only"])
    manager.create_skillset("extra", sources=["./extra-only"])
    manager.add_include("test", "base")
    manager.add_source("test", "./third-only")
    path = root.parent / "skillsets.local.toml"
    before = path.read_text(encoding="utf-8")

    cases = [
        ("create_skillset", {"name": "other", "sources": ["gh:acme/lib/skills/x"]}, "would create skillset 'other' in "),
        ("edit_skillset", {"name": "test", "title": "Preview"}, "would update skillset 'test' in "),
        ("delete_skillset", {"name": "extra"}, "would delete skillset 'extra' in "),
        ("add_source", {"name": "test", "source": "gh:acme/lib/skills/y"}, "would update skillset 'test' in "),
        ("remove_source", {"name": "test", "source": "./third-only"}, "would update skillset 'test' in "),
        ("add_include", {"name": "test", "included": "extra"}, "would update skillset 'test' in "),
        ("remove_include", {"name": "test", "included": "base"}, "would update skillset 'test' in "),
    ]
    async with Client(server) as client:
        for tool, arguments, expected in cases:
            result = await client.call_tool(tool, {**arguments, "dry_run": True})
            assert result.data.startswith(expected)
            assert "--- " in result.data
            assert "+++ " in result.data
            assert path.read_text(encoding="utf-8") == before
        assert sorted(item["name"] for item in (await client.call_tool("list_skills")).data) == [
            "extra-only",
            "shared",
            "third-only",
        ]


@pytest.fixture
def server(make_skill: WRITE) -> FastMCP:
    root = make_skill("shared", description="Common rules.", files={"references/procedures.md": "Procedure text.\n"})
    make_skill("alpha-only", description="Alpha rules.")
    skillset = Skillset(name="test", title="Test Writer", description="A test skillset.", sources=(), path=Path("conf.toml"))
    return build_server(skillset, discover_skills(root.parent))


@pytest.fixture
def managed_server(tmp_path: Path, make_skill: WRITE, fake_home: Path) -> tuple[FastMCP, manage.Manager, Path]:
    """A server whose catalogue re-resolves from disk, with its manage tools bound to tmp_path."""
    root = make_skill("shared", description="Common rules.")
    make_skill("extra-only", description="Extra rules.")
    manager = manage.Manager(cwd=tmp_path, home=fake_home)
    manager.create_skillset("test", sources=["./shared"], title="Test Writer", description="A test skillset.")
    cache = tmp_path / "cache"
    cache.mkdir(exist_ok=True)

    def reload() -> list[Skill]:
        loaded = load_config(declaration.scope_files(tmp_path, fake_home))
        return list(resolve_skillset(loaded, cache, "test").skills)

    skillset = Skillset(name="test", title="Test Writer", description="A test skillset.", sources=(), path=Path("conf.toml"))
    return build_server(skillset, reload(), manager=manager, reload=reload), manager, root
