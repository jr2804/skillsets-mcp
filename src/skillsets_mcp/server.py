"""Build the MCP server for the active skillset."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from fastmcp import FastMCP, Skill
from fastmcp.exceptions import ToolError
from fastmcp.skills.provider import SkillCatalogProvider

from skillsets_mcp import manage
from skillsets_mcp.config import Skillset
from skillsets_mcp.errors import SkillsetsError

INSTRUCTIONS = """\
{intro}

This server offers {count} skill(s). Each one is an MCP resource — `skill://<name>/SKILL.md` plus its \
reference files — and is also served through the MCP skills extension (`skills/list`, `skills/get`).

When your host does not surface the skills extension, call `list_skills()` for the catalogue and \
`read_skill(name, path="SKILL.md")` for one file. Load the skill whose description matches the task \
before you write anything.
"""

MANAGE_INSTRUCTIONS = """\

This server can also manage the configuration it serves: `create_skillset`, `edit_skillset` and \
`delete_skillset` maintain whole skillsets, and `add_source`, `remove_source`, `add_include` and \
`remove_include` change one skillset's contents. They write to the project scope by default \
(`scope="user"` — also spelled `global` — writes `~/.config/skillsets/`); pass `file` to name the exact \
.toml file. A change takes effect immediately; `refresh_skills` re-reads the files after an external edit.
"""


class _LiveSkills(SkillCatalogProvider):
    """A catalogue reloaded from ``load`` on every request.

    ``build_server`` uses it when a reload callable is given — ``serve`` passes
    one that re-resolves the configuration — so a skillset managed over MCP (or
    edited on disk) changes what this server offers without a restart.
    """

    def __init__(self, load: Callable[[], Sequence[Skill]]) -> None:
        super().__init__()
        self._load = load

    async def load_skills(self) -> list[Skill]:
        return list(self._load())


def build_server(
    skillset: Skillset,
    skills: Sequence[Skill],
    *,
    manager: manage.Manager | None = None,
    reload: Callable[[], Sequence[Skill]] | None = None,
) -> FastMCP:
    """The server for one skillset; ``skills`` must be non-empty.

    With ``manager``, the manage tools are offered alongside the skill tools —
    the same operations, scopes and file rules as the library API and the CLI,
    bound to the directory and home this server was launched from. With
    ``reload``, the catalogue is re-resolved per request instead of frozen.
    """
    intro = f"The {skillset.title or skillset.name} skillset."
    if skillset.description:
        intro = f"{intro} {skillset.description}"
    instructions = INSTRUCTIONS.format(intro=intro, count=len(skills))
    if manager is not None:
        instructions += MANAGE_INSTRUCTIONS
    mcp = FastMCP(name=f"skillsets ({skillset.name})", instructions=instructions)
    if reload is not None:
        mcp.add_provider(_LiveSkills(reload))
    else:
        mcp.add_provider(SkillCatalogProvider(list(skills)))

    def current() -> list[Skill]:
        return list(reload()) if reload is not None else list(skills)

    @mcp.tool
    def list_skills() -> list[dict[str, str]]:
        """List the offered skills and the description that says when to use each one."""
        return [{"name": skill.name, "description": skill.description} for skill in current()]

    @mcp.tool
    def read_skill(name: str, path: str = "SKILL.md") -> str:
        """Read one skill: its SKILL.md by default, or a reference file such as ``references/procedures.md``."""
        skill = {item.name: item for item in current()}.get(name)
        if skill is None:
            raise ToolError(f"unknown skill {name!r} — call list_skills for the catalogue")
        if path not in skill.files:
            available = ", ".join(sorted(skill.files)) or "none"
            raise ToolError(f"{name} has no file {path!r} — available: {available}")
        return _as_text(skill.files[path])

    if manager is not None:
        _manage_tools(mcp, manager, reload)

    return mcp


def _manage_tools(mcp: FastMCP, manager: manage.Manager, reload: Callable[[], Sequence[Skill]] | None) -> None:
    """The same manage operations the CLI offers, as MCP tools.

    ``scope`` is ``project`` (default) or ``user``/``global``; ``file`` names
    the exact .toml file and overrides the scope. A refusal is a tool error,
    and a write that would leave the configuration unloadable is rolled back
    by the library before the error is raised.
    """

    def run(verb: str, would: str, name: str, write: Callable[[], manage.Change], *, dry_run: bool = False) -> str:
        try:
            change = write()
        except SkillsetsError as exc:
            raise ToolError(str(exc)) from exc
        if dry_run:
            message = f"would {would} skillset {name!r} in {change.path}"
            diff = change.diff()
            return f"{message}\n{diff}" if diff else message
        message = f"{verb} skillset {name!r} in {change.path}"
        if reload is not None:
            try:
                message += f" — the server now serves {len(reload())} skill(s)"
            except SkillsetsError as exc:
                message += f"; note: the catalogue does not resolve right now ({exc}) — run sync, then refresh_skills"
        return message

    @mcp.tool
    def create_skillset(
        name: str,
        *,
        sources: list[str | dict[str, Any]] | None = None,
        include: list[str] | None = None,
        title: str = "",
        description: str = "",
        scope: str = "project",
        file: str | None = None,
        dry_run: bool = False,
    ) -> str:
        """Create a skillset in the project (default) or user/global scope, in ``file`` or the closest applicable file."""
        return run(
            "created",
            "create",
            name,
            lambda: manager.create_skillset(
                name,
                sources=sources or [],
                include=include or [],
                title=title,
                description=description,
                scope=scope,
                file=Path(file) if file else None,
                dry_run=dry_run,
            ),
            dry_run=dry_run,
        )

    @mcp.tool
    def edit_skillset(
        name: str,
        *,
        title: str | None = None,
        description: str | None = None,
        scope: str = "project",
        file: str | None = None,
        dry_run: bool = False,
    ) -> str:
        """Set a skillset's title/description (an empty string removes the key) in the file that defines it."""
        return run(
            "updated",
            "update",
            name,
            lambda: manager.edit_skillset(
                name,
                title=title,
                description=description,
                scope=scope,
                file=Path(file) if file else None,
                dry_run=dry_run,
            ),
            dry_run=dry_run,
        )

    @mcp.tool
    def delete_skillset(name: str, scope: str = "project", file: str | None = None, dry_run: bool = False) -> str:
        """Delete a skillset's table from the file that defines it; the file goes too when it empties."""
        return run(
            "deleted",
            "delete",
            name,
            lambda: manager.delete_skillset(name, scope=scope, file=Path(file) if file else None, dry_run=dry_run),
            dry_run=dry_run,
        )

    @mcp.tool
    def add_source(
        name: str,
        source: str | dict[str, Any],
        *,
        all_: bool = False,
        scope: str = "project",
        file: str | None = None,
        dry_run: bool = False,
    ) -> str:
        """Add a source — or, with ``all_``, one source per discovered skill directory — to a skillset."""
        return run(
            "updated",
            "update",
            name,
            lambda: manager.add_source(
                name,
                source,
                scope=scope,
                file=Path(file) if file else None,
                dry_run=dry_run,
                all_=all_,
            ),
            dry_run=dry_run,
        )

    @mcp.tool
    def remove_source(
        name: str,
        source: str | dict[str, Any],
        scope: str = "project",
        file: str | None = None,
        dry_run: bool = False,
    ) -> str:
        """Remove a source from a skillset, matched by locator, ref and options."""
        return run(
            "updated",
            "update",
            name,
            lambda: manager.remove_source(name, source, scope=scope, file=Path(file) if file else None, dry_run=dry_run),
            dry_run=dry_run,
        )

    @mcp.tool
    def add_include(
        name: str,
        included: str,
        scope: str = "project",
        file: str | None = None,
        dry_run: bool = False,
    ) -> str:
        """Include another skillset in this one — the same effect as ``include = [...]``."""
        return run(
            "updated",
            "update",
            name,
            lambda: manager.add_include(name, included, scope=scope, file=Path(file) if file else None, dry_run=dry_run),
            dry_run=dry_run,
        )

    @mcp.tool
    def remove_include(
        name: str,
        included: str,
        scope: str = "project",
        file: str | None = None,
        dry_run: bool = False,
    ) -> str:
        """Stop including a skillset in this one."""
        return run(
            "updated",
            "update",
            name,
            lambda: manager.remove_include(name, included, scope=scope, file=Path(file) if file else None, dry_run=dry_run),
            dry_run=dry_run,
        )

    if reload is not None:

        @mcp.tool
        def refresh_skills() -> str:
            """Re-resolve the served skillset from disk and report how many skills it now has."""
            try:
                return f"the server now serves {len(reload())} skill(s)"
            except SkillsetsError as exc:
                raise ToolError(str(exc)) from exc


def _as_text(value: str | bytes) -> str:
    return value.decode("utf-8") if isinstance(value, bytes) else value
