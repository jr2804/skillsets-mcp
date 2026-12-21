"""Command-line argument types shared by the commands."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from cyclopts import Parameter

CONFIG_ENV = "SKILLSETS_CONFIG"
CACHE_ENV = "SKILLSETS_CACHE"

ConfigOption = Annotated[
    list[str] | None,
    Parameter(name="--config", help="Configuration file, directory or remote source; repeatable. Uses the discovered hierarchy when omitted."),
]
CacheOption = Annotated[Path | None, Parameter(name="--cache", help="Cache directory for synced sources.")]
SkillsetOption = Annotated[
    str | None,
    Parameter(name="--skillset", help="Skillset to serve or list; defaults to the only declared one."),
]
ValidateSkillsetOption = Annotated[
    str | None,
    Parameter(name="--skillset", help="Skillset to check; every declared skillset by default."),
]
InstallTarget = Annotated[
    Path | None,
    Parameter(
        name="--to",
        help="File or directory to write; defaults to the conf.d file under ~/.config/skillsets named after the repository.",
    ),
]
PinOption = Annotated[
    str,
    Parameter(name="--pin", help="What to pin installed sources to.", choices=["commit", "tag", "none"]),
]
RefOption = Annotated[str | None, Parameter(name="--ref", help="Branch or tag to install from.")]
ListOption = Annotated[bool, Parameter(name="--list", help="Show the skillsets the repository declares, without installing.")]
JsonOption = Annotated[bool, Parameter(name="--json", help="Print the --list result as one JSON document; only valid together with --list.")]
NamespaceOption = Annotated[
    str | None,
    Parameter(
        name="--namespace",
        help=(
            "Prefix the installed skillset names with this (letters, digits, '.', '_' and '-') instead of the "
            "repository name. Installing again with a namespace adds a second, prefixed set of tables next to the "
            "unprefixed one; --force rewrites the file from scratch."
        ),
    ),
]
ForceOption = Annotated[bool, Parameter(name="--force", help="Overwrite a file that install did not write.")]
Transport = Annotated[str, Parameter(help="Transport to serve on: stdio or http.")]
Host = Annotated[str, Parameter(help="Host to bind for the http transport.")]
Port = Annotated[int, Parameter(help="Port to bind for the http transport.")]
