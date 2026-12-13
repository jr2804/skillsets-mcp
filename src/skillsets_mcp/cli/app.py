"""The skillsets-mcp command-line application."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

from cyclopts import App

from skillsets_mcp.cli import commands


def _get_version() -> str:
    try:
        return version("skillsets-mcp")
    except PackageNotFoundError:
        return "0.0.0"


app = App(
    name="skillsets-mcp",
    help="Serve named sets of agent skills (skillsets) over the Model Context Protocol.",
    version=_get_version,
    version_flags=["--version", "-v"],
)
app.command(commands.serve)
app.command(commands.catalog)
app.command(commands.check)
app.command(commands.validate, alias="validate-skillsets")
app.command(commands.sync)
app.command(commands.install)
app.register_install_completion_command()


def main() -> None:
    """Entry point for the ``skillsets-mcp`` script."""
    app()
