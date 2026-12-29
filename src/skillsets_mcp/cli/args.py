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
LockOption = Annotated[
    Path | None,
    Parameter(name="--lock", help="Lock file to read or write instead of <cache>/skills.lock.toml; falls back to SKILLSETS_LOCK."),
]
LockedOption = Annotated[
    bool,
    Parameter(
        name="--locked",
        help="Require the lock file (or SKILLSETS_LOCKED) and verify every git source against it; never clone or fetch.",
    ),
]
FrozenOption = Annotated[
    bool,
    Parameter(name="--frozen", help="Sync to the locked commits and refuse if the lock would change or an entry is missing."),
]
OfflineOption = Annotated[
    bool,
    Parameter(name="--offline", help="Never fetch or clone; use only sync'ed checkouts (or SKILLSETS_OFFLINE=1)."),
]
TrustedOnlyOption = Annotated[
    bool,
    Parameter(name="--trusted-only", help="Refuse sources not allowed by ~/.config/skillsets/trust.toml (or SKILLSETS_TRUSTED_ONLY=1)."),
]
TrustPathOption = Annotated[bool, Parameter(name="--path", help="Treat the entry as a local path root rather than a git pattern.")]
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
JsonOption = Annotated[bool, Parameter(name="--json", help="Print one JSON document instead of text (install requires --list).")]
DryRunOption = Annotated[bool, Parameter(name="--dry-run", help="Show the change and its unified diff without writing anything.")]
AllOption = Annotated[
    bool,
    Parameter(name="--all", help="Search anywhere in the repository, not only the conventional skills/ root, and add one source per skill directory."),
]
FallbackOption = Annotated[
    bool,
    Parameter(
        name="--fallback",
        help="Install a repository that declares no skillsets as one skillset named after it, built from its discoverable skills.",
    ),
]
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
ScopeOption = Annotated[
    str,
    Parameter(
        name="--scope",
        help="Where a managed skillset lives: project (default) or user/global (~/.config/skillsets).",
        choices=["project", "user", "global"],
    ),
]
FileOption = Annotated[
    Path | None,
    Parameter(
        name="--file",
        help="The exact .toml file to write; overrides --scope. Defaults to the closest applicable file.",
    ),
]
TitleOption = Annotated[str | None, Parameter(name="--title", help="Skillset title; an empty string removes it (edit).")]
DescriptionOption = Annotated[
    str | None,
    Parameter(name="--description", help="Skillset description; an empty string removes it (edit)."),
]
ManageSourceOption = Annotated[
    list[str] | None,
    Parameter(name="--source", help="A source to declare; repeatable."),
]
ManageIncludeOption = Annotated[
    list[str] | None,
    Parameter(name="--include", help="A skillset to include; repeatable."),
]
SourceRefOption = Annotated[str | None, Parameter(name="--ref", help="Pin this git source to a ref.")]
SourceOptionalOption = Annotated[bool, Parameter(name="--optional", help="Skip this source with a warning when it cannot be resolved.")]
SourceKindOption = Annotated[
    str,
    Parameter(name="--kind", help="Source kind: skills (default) or skillsets (a remote declaration).", choices=["skills", "skillsets"]),
]
SelectOption = Annotated[list[str] | None, Parameter(name="--select", help="Only skills whose name matches this glob or re: pattern; repeatable.")]
ExcludeOption = Annotated[
    list[str] | None,
    Parameter(name="--exclude", help="Drop skills whose name matches this glob or re: pattern; repeatable."),
]
OmitOption = Annotated[
    list[str] | None,
    Parameter(name="--omit", help="Omit files matching this glob relative to each skill directory; repeatable."),
]
FrontmatterOption = Annotated[
    list[str] | None,
    Parameter(
        name="--frontmatter",
        help="Override a skill frontmatter key as KEY=VALUE (TOML when it parses, else a string); repeatable.",
    ),
]
FrontmatterRemoveOption = Annotated[
    list[str] | None,
    Parameter(name="--frontmatter-remove", help="Remove a top-level frontmatter key; repeatable."),
]
PatchOption = Annotated[
    list[str] | None,
    Parameter(
        name="--patch",
        help="Unified diff to apply to each skill directory, relative to the declaring config file; repeatable.",
    ),
]
DirOption = Annotated[
    list[Path] | None,
    Parameter(
        name="--dir",
        help="Target directory for linked skills; repeatable. Defaults to .agents/skills in the project (or ~/.agents/skills with --global).",
    ),
]
GlobalOption = Annotated[
    bool,
    Parameter(name="--global", help="Use ~/.agents/skills as the default target when --dir is omitted."),
]
PruneOption = Annotated[
    bool,
    Parameter(name="--prune", help="Remove untouched entries owned by the link manifest that are no longer in the skillset."),
]
CopyOption = Annotated[bool, Parameter(name="--copy", help="Copy skill files instead of creating symlinks.")]
SymlinkOption = Annotated[bool, Parameter(name="--symlink", help="Create symlinks to each skill directory instead of copying.")]
StrictOption = Annotated[
    bool,
    Parameter(name="--strict", help="Fail without making changes when a target entry conflicts with an unowned file or a modified link."),
]
Transport = Annotated[str, Parameter(help="Transport to serve on: stdio or http.")]
Host = Annotated[str, Parameter(help="Host to bind for the http transport.")]
Port = Annotated[int, Parameter(help="Port to bind for the http transport.")]
