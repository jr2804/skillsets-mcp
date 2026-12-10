"""Build the MCP server for the active skillset."""

from __future__ import annotations

from collections.abc import Sequence

from fastmcp import FastMCP, Skill
from fastmcp.exceptions import ToolError
from fastmcp.skills.provider import SkillCatalogProvider

from skillsets_mcp.config import Skillset

INSTRUCTIONS = """\
{intro}

This server offers {count} skill(s). Each one is an MCP resource — `skill://<name>/SKILL.md` plus its \
reference files — and is also served through the MCP skills extension (`skills/list`, `skills/get`).

When your host does not surface the skills extension, call `list_skills()` for the catalogue and \
`read_skill(name, path="SKILL.md")` for one file. Load the skill whose description matches the task \
before you write anything.
"""


def build_server(skillset: Skillset, skills: Sequence[Skill]) -> FastMCP:
    """The server for one skillset; ``skills`` must be non-empty."""
    intro = f"The {skillset.title or skillset.name} skillset."
    if skillset.description:
        intro = f"{intro} {skillset.description}"
    mcp = FastMCP(
        name=f"skillsets ({skillset.name})",
        instructions=INSTRUCTIONS.format(intro=intro, count=len(skills)),
    )
    mcp.add_provider(SkillCatalogProvider(list(skills)))
    by_name = {skill.name: skill for skill in skills}

    @mcp.tool
    def list_skills() -> list[dict[str, str]]:
        """List the offered skills and the description that says when to use each one."""
        return [{"name": skill.name, "description": skill.description} for skill in skills]

    @mcp.tool
    def read_skill(name: str, path: str = "SKILL.md") -> str:
        """Read one skill: its SKILL.md by default, or a reference file such as ``references/procedures.md``."""
        skill = by_name.get(name)
        if skill is None:
            raise ToolError(f"unknown skill {name!r} — call list_skills for the catalogue")
        if path not in skill.files:
            available = ", ".join(sorted(skill.files)) or "none"
            raise ToolError(f"{name} has no file {path!r} — available: {available}")
        return _as_text(skill.files[path])

    return mcp


def _as_text(value: str | bytes) -> str:
    return value.decode("utf-8") if isinstance(value, bytes) else value
