#!/usr/bin/env python3
"""Install dev-feature tools, MCP servers, and skillsets.

The TOML manifests in ``.config/mise/dev-features/`` and the skillset files in
``.config/skillsets/conf.d/`` are the single source of truth: edit them (add or
remove tool/MCP entries, edit skillset sources) and re-run the mise task. This
script is what ``mise run add-mcp-servers`` invokes.

Tools are pinned into gitignored ``mise.local.toml`` with
``mise use --env local``; MCP servers are registered with ``bun x add-mcp``.
Only installation failures affect the exit code.

Each skillset gets one MCP server (``skillsets-<name>``) that serves its
skills; nothing is copied into the project.
"""

from __future__ import annotations

import argparse
import json
import shlex
import subprocess
import sys
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

FEATURES = Path(__file__).resolve().parents[1] / "dev-features"
SKILLSETS = Path(__file__).resolve().parents[2] / "skillsets" / "conf.d"


@dataclass(frozen=True, slots=True)
class Command:
    """Immutable CLI invocation; chain .arg()/.opt() to build, .run() to execute."""

    argv: tuple[str, ...] = ()

    def arg(self, *values: str) -> Command:
        """Append positional arguments."""
        return Command(self.argv + values)

    def opt(self, flag: str, *values: str) -> Command:
        """Append a flag together with its values (e.g. ``.opt("-n", "name")``)."""
        return Command(self.argv + (flag, *values))

    def run(self) -> bool:
        """Echo and execute the command; return True on exit code 0."""
        print(f"$ {shlex.join(self.argv)}", flush=True)
        return subprocess.run(self.argv, check=False).returncode == 0


@dataclass(frozen=True, slots=True)
class Tool:
    """One ``[tools]`` entry of a dev-feature manifest."""

    category: str
    name: str
    value: str | dict[str, object] = "latest"

    @property
    def tool_options(self) -> dict[str, object]:
        """mise ``--tool-option`` keys for inline-table values."""
        return self.value if isinstance(self.value, dict) else {}

    @property
    def mise_spec(self) -> str:
        """mise use spec honoring ``value``.

        An inline TOML table -> bare ``name`` (its ``version``/``extras``/
        ``uvx_args`` become ``--tool-option`` flags); a plain value ->
        ``name@<value>`` (empty/``latest`` -> ``name@latest``).
        """
        if isinstance(self.value, dict):
            return self.name
        return f"{self.name}@{self.value or 'latest'}"

    def mise_use_command(self, mise_env: str | None = None) -> Command:
        """Build ``mise use``; inline-table values expand to ``--tool-option``."""
        cmd = Command(("mise", "use"))
        for key, value in self.tool_options.items():
            cmd = cmd.opt("--tool-option", f"{key}={_inline_value(value)}")
        cmd = cmd.arg(self.mise_spec)
        if mise_env:
            cmd = cmd.opt("--env", mise_env)
        return cmd


@dataclass(frozen=True, slots=True)
class McpServer:
    """One ``[_.mcp.<name>]`` entry of a dev-feature manifest."""

    category: str
    name: str
    command: str

    def add_command(self, agent: str) -> Command:
        """Build the ``add-mcp`` registration command."""
        return Command(("bun", "x", "add-mcp", self.command)).opt("-y").opt("-a", agent).opt("-n", self.name)


def _inline_value(value: object) -> str:
    """Serialize a TOML value for ``mise use --tool-option``."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return str(value)
    if isinstance(value, list):
        return f"[{', '.join(_inline_value(item) for item in value)}]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{key} = {_inline_value(item)}" for key, item in value.items()) + "}"
    return json.dumps(str(value))


def _manifests() -> Iterator[tuple[str, dict[str, object]]]:
    """Yield ``(category, document)`` for every dev-feature manifest, sorted by file name."""
    for path in sorted(FEATURES.glob("*.toml")):
        with path.open("rb") as f:
            yield path.stem, tomllib.load(f)


def _table(document: dict[str, object], *keys: str) -> dict[str, object]:
    """Walk nested tables, returning an empty dict when a level is missing."""
    node: object = document
    for key in keys:
        if not isinstance(node, dict):
            return {}
        node = node.get(key, {})
    return node if isinstance(node, dict) else {}


def load_tools() -> list[Tool]:
    """Tools declared in every ``[tools]`` table of the dev-feature manifests."""
    return [
        Tool(
            category=category,
            name=str(name),
            value=value if isinstance(value, str | dict) else str(value),
        )
        for category, document in _manifests()
        for name, value in _table(document, "tools").items()
    ]


def load_mcp_servers() -> list[McpServer]:
    """MCP servers declared in every ``[_.mcp.<name>]`` table of the manifests."""
    servers: list[McpServer] = []
    for category, document in _manifests():
        for name, config in _table(document, "_", "mcp").items():
            command = config.get("command", "") if isinstance(config, dict) else ""
            if command:
                servers.append(McpServer(category=category, name=str(name), command=str(command)))
    return servers


def skillsets() -> list[str]:
    """Names of the skillsets declared in ``.config/skillsets/conf.d/``, sorted."""
    names: set[str] = set()
    for path in sorted(SKILLSETS.glob("*.toml")):
        with path.open("rb") as f:
            names.update(tomllib.load(f).get("skillsets", {}))
    return sorted(names)


def add_mcp_servers(agent: str, mise_env: str | None = None) -> int:
    """Pin declared tools and register declared MCP servers."""
    failures = 0
    for tool in load_tools():
        failures += not tool.mise_use_command(mise_env).run()
    for server in load_mcp_servers():
        failures += not server.add_command(agent).run()
    return failures


def add_skillsets(agent: str) -> int:
    """Register one MCP server (``skillsets-<name>``) per declared skillset."""
    failures = 0
    for name in skillsets():
        # ``--config`` names the project's skillset directory outright: plain
        # discovery would depend on where the assistant starts the server.
        serve = Command(("uvx", "skillsets-mcp", "serve", "--config", ".config/skillsets", "--skillset", name))
        failures += not Command(("bun", "x", "add-mcp", shlex.join(serve.argv))).opt("-y").opt("-a", agent).opt("-n", f"skillsets-{name}").run()
    return failures


def main(argv: list[str] | None = None) -> int:
    """Dispatch a subcommand; return a nonzero exit code if anything failed."""
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    mcp = sub.add_parser("add-mcp-servers", help="install dev-feature tools and register MCP servers and skillsets")
    mcp.add_argument("ai_agent", nargs="+", help="target assistant(s): claude-code, codex, opencode, ...")
    args = parser.parse_args(argv)

    failures = 0
    if args.command == "add-mcp-servers":
        for agent in args.ai_agent:
            failures += add_mcp_servers(agent, mise_env="local")
            failures += add_skillsets(agent)
    if failures:
        print(f"{failures} command(s) failed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
