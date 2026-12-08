"""Command-line argument types shared by the commands."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from cyclopts import Parameter

CONFIG_ENV = "SKILLSETS_CONFIG"
CACHE_ENV = "SKILLSETS_CACHE"

ConfigOption = Annotated[
    list[Path] | None,
    Parameter(name="--config", help="Configuration file or directory; repeatable. Uses the discovered hierarchy when omitted."),
]
CacheOption = Annotated[Path | None, Parameter(name="--cache", help="Cache directory for synced sources.")]
SkillsetOption = Annotated[
    str | None,
    Parameter(name="--skillset", help="Skillset to serve or list; defaults to the only declared one."),
]
InstallTarget = Annotated[
    Path | None,
    Parameter(name="--to", help="File or directory to write; defaults to ~/.config/skillsets/conf.d/<owner>-<repo>.toml."),
]
PinOption = Annotated[
    str,
    Parameter(name="--pin", help="What to pin installed sources to.", choices=["commit", "tag", "none"]),
]
RefOption = Annotated[str | None, Parameter(name="--ref", help="Branch or tag to install from.")]
ListOption = Annotated[bool, Parameter(name="--list", help="Show the skillsets the repository declares, without installing.")]
ForceOption = Annotated[bool, Parameter(name="--force", help="Overwrite a file that install did not write.")]
Transport = Annotated[str, Parameter(help="Transport to serve on: stdio or http.")]
Host = Annotated[str, Parameter(help="Host to bind for the http transport.")]
Port = Annotated[int, Parameter(help="Port to bind for the http transport.")]
