"""The user-layer trust list for ``--trusted-only`` resolution."""

from __future__ import annotations

import json
import os
import tomllib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from skillsets_mcp import git
from skillsets_mcp.errors import ConfigError
from skillsets_mcp.sources import GitSource, SkillSource

TRUSTED_ONLY_ENV = "SKILLSETS_TRUSTED_ONLY"
TRUST_RELATIVE = Path(".config") / "skillsets" / "trust.toml"
_KEYS = {"version", "git", "paths"}


@dataclass(frozen=True)
class TrustPolicy:
    """Allowed git patterns and local path roots; stored in the user layer only."""

    git: tuple[str, ...] = ()
    paths: tuple[str, ...] = ()
    path: Path | None = None


def is_trusted_only(flag: bool = False) -> bool:
    """Whether trusted-only mode is on via ``--trusted-only`` or ``SKILLSETS_TRUSTED_ONLY``."""
    if flag:
        return True
    raw = os.environ.get(TRUSTED_ONLY_ENV, "").strip().lower()
    return raw not in {"", "0", "false", "no", "off"}


def add_trust(entry: str, *, path: bool = False, home: Path | None = None) -> TrustPolicy:
    """Add a git pattern or local path root to the user trust list."""
    policy = read_trust(home)
    if path:
        resolved = str(Path(entry).expanduser().resolve())
        paths = policy.paths if resolved in policy.paths else (*policy.paths, resolved)
        updated = TrustPolicy(git=policy.git, paths=paths, path=policy.path)
    else:
        git_patterns = policy.git if entry in policy.git else (*policy.git, entry)
        updated = TrustPolicy(git=git_patterns, paths=policy.paths, path=policy.path)
    write_trust(updated, home)
    return updated


def remove_trust(entry: str, *, path: bool = False, home: Path | None = None) -> TrustPolicy:
    """Remove an entry from the user trust list."""
    policy = read_trust(home)
    if path:
        resolved = str(Path(entry).expanduser().resolve())
        remaining = tuple(item for item in policy.paths if item != resolved)
        found = len(remaining) != len(policy.paths)
        updated = TrustPolicy(git=policy.git, paths=remaining, path=policy.path)
    else:
        remaining_git = tuple(item for item in policy.git if item != entry)
        found = len(remaining_git) != len(policy.git)
        updated = TrustPolicy(git=remaining_git, paths=policy.paths, path=policy.path)
    if not found:
        raise ConfigError(f"{entry!r} is not in {policy.path or trust_path(home)}")
    write_trust(updated, home)
    return updated


def read_trust(home: Path | None = None) -> TrustPolicy:
    """Read the user trust list; a missing file is an empty policy."""
    path = trust_path(home)
    if not path.exists():
        return TrustPolicy(path=path)
    try:
        data: Any = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: invalid trust file")
    unknown = set(data) - _KEYS
    if unknown:
        raise ConfigError(f"{path}: unknown key(s): {', '.join(sorted(unknown))}")
    if data.get("version") != 1:
        raise ConfigError(f"{path}: unsupported trust version {data.get('version')!r}")
    return TrustPolicy(
        git=_strings(data.get("git", []), "git", path),
        paths=_strings(data.get("paths", []), "paths", path),
        path=path,
    )


def _strings(value: object, key: str, path: Path) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        raise ConfigError(f"{path}: '{key}' must be a list of non-empty strings")
    return tuple(value)


def write_trust(policy: TrustPolicy, home: Path | None = None) -> Path:
    """Write the user trust list canonically."""
    path = policy.path or trust_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "version = 1",
        f"git = {json.dumps(list(policy.git))}",
        f"paths = {json.dumps(list(policy.paths))}",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return path


def trust_path(home: Path | None = None) -> Path:
    """The fixed user-layer trust file; no project file can supply it."""
    return (home or Path.home()) / TRUST_RELATIVE


def allowed_roots(files: Iterable[Path], *, cwd: Path | None = None) -> tuple[Path, ...]:
    """The project/config roots local sources may stay within when trust is enforced."""
    roots: list[Path] = []
    seen: set[Path] = set()

    def include(path: Path) -> None:
        resolved = path.resolve()
        if resolved not in seen:
            seen.add(resolved)
            roots.append(resolved)

    include(cwd or Path.cwd())
    for file in files:
        include(file.parent)
        repo = git.repo_root(file.parent)
        if repo is not None:
            include(repo)
    return tuple(roots)


def require_source(
    source: SkillSource,
    *,
    policy: TrustPolicy,
    base: Path | None = None,
    extra_roots: Sequence[Path] = (),
) -> None:
    """Refuse a source the policy does not trust."""
    if isinstance(source, GitSource):
        if any(fnmatchcase(source.locator, pattern) or fnmatchcase(source.url, pattern) for pattern in policy.git):
            return
        raise ConfigError(f"source {source.locator!r} is not trusted — allow it with: skillsets-mcp trust-add {source.locator}")
    path = source.path.expanduser()
    if not path.is_absolute():
        path = (base or Path.cwd()) / path
    target = path.resolve()
    roots = [*(base or Path.cwd(),), *extra_roots, *(Path(item).expanduser() for item in policy.paths)]
    if any(_within(target, root) for root in roots):
        return
    raise ConfigError(f"source {source.locator!r} is not trusted — allow it with: skillsets-mcp trust-add --path {source.locator}")


def _within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root.resolve())
    except ValueError:
        return False
    return True
