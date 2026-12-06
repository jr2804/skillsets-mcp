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

    assert [str(skill.uri) for skill in result.skills] == ["skill://etsi-only/SKILL.md", "skill://sdo-common/SKILL.md"]


async def test_extension_reads_a_skill(server: FastMCP) -> None:
    async with Client(server, extensions=[SkillsClientExtension()]) as client:
        result = await client.session.send_request(GetSkillRequest(params=GetSkillParams(uri="skill://sdo-common/SKILL.md")), GetSkillResult)
        contents = await client.read_resource("skill://sdo-common/SKILL.md")

    assert result.skill.frontmatter.name == "sdo-common"
    assert {str(resource.uri) for resource in result.skill.resources} == {
        "skill://sdo-common/SKILL.md",
        "skill://sdo-common/references/procedures.md",
    }
    assert contents[0].text.startswith("---")


async def test_list_skills_tool(server: FastMCP) -> None:
    async with Client(server) as client:
        result = await client.call_tool("list_skills")

    assert [item["name"] for item in result.data] == ["etsi-only", "sdo-common"]
    assert result.data[0]["description"] == "ETSI rules."


async def test_read_skill_default_and_reference(server: FastMCP) -> None:
    async with Client(server) as client:
        default = await client.call_tool("read_skill", {"name": "sdo-common"})
        reference = await client.call_tool("read_skill", {"name": "sdo-common", "path": "references/procedures.md"})

    assert "name: sdo-common" in default.content[0].text
    assert reference.content[0].text == "Procedure text.\n"


async def test_read_skill_unknown_name(server: FastMCP) -> None:
    async with Client(server) as client:
        with pytest.raises(ToolError, match="unknown skill 'nope' — call list_skills"):
            await client.call_tool("read_skill", {"name": "nope"})


async def test_read_skill_unknown_path(server: FastMCP) -> None:
    async with Client(server) as client:
        with pytest.raises(ToolError, match="has no file 'missing.md'"):
            await client.call_tool("read_skill", {"name": "sdo-common", "path": "missing.md"})


def test_an_empty_description_leaves_no_gap(make_skill: WRITE) -> None:
    root = make_skill("solo")
    skillset = Skillset(name="plain", title="Plain", description="", groups=None, path=Path("conf.toml"))
    server = build_server(skillset, discover_skills(root.parent))
    assert "The Plain skillset.\n\nThis server offers 1 skill(s)." in (server.instructions or "")


@pytest.fixture
def server(make_skill: WRITE) -> FastMCP:
    root = make_skill("sdo-common", description="Common rules.", files={"references/procedures.md": "Procedure text.\n"})
    make_skill("etsi-only", description="ETSI rules.")
    skillset = Skillset(name="test", title="Test Writer", description="A test skillset.", groups=None, path=Path("conf.toml"))
    return build_server(skillset, discover_skills(root.parent))


def test_as_text() -> None:
    assert _as_text("text") == "text"
    assert _as_text(b"bytes") == "bytes"
