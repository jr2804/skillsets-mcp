"""Tests for the MCP server surface."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.skills import SkillsClientExtension
from fastmcp.skills.models import GetSkillParams, GetSkillRequest, GetSkillResult, ListSkillsParams, ListSkillsRequest, ListSkillsResult

from skillsets_mcp.catalog import discover_skills
from skillsets_mcp.config import Skillset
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


@pytest.fixture
def server(make_skill: WRITE) -> FastMCP:
    root = make_skill("shared", description="Common rules.", files={"references/procedures.md": "Procedure text.\n"})
    make_skill("alpha-only", description="Alpha rules.")
    skillset = Skillset(name="test", title="Test Writer", description="A test skillset.", sources=(), path=Path("conf.toml"))
    return build_server(skillset, discover_skills(root.parent))


def test_as_text() -> None:
    assert _as_text("text") == "text"
    assert _as_text(b"bytes") == "bytes"
