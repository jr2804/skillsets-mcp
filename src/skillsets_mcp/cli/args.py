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
Transport = Annotated[str, Parameter(help="Transport to serve on: stdio or http.")]
Host = Annotated[str, Parameter(help="Host to bind for the http transport.")]
Port = Annotated[int, Parameter(help="Port to bind for the http transport.")]
