"""Where synced git sources live, and the lock file recording their commits."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from skillsets_mcp import git
from skillsets_mcp.errors import ConfigError
from skillsets_mcp.sources import GitSource

CACHE_ENV = "SKILLSETS_CACHE"
LOCK_ENV = "SKILLSETS_LOCK"
LOCKED_ENV = "SKILLSETS_LOCKED"
OFFLINE_ENV = "SKILLSETS_OFFLINE"
LOCK_NAME = "skills.lock.toml"
DEFAULT_CACHE_DIR = Path(".cache") / "skillsets"
_CHECKSUM = re.compile(r"sha256:[0-9a-f]{64}")


@dataclass(frozen=True)
class LockEntry:
    """One resolved git source."""

    url: str
    ref: str
    commit: str
    checksum: str | None = None


@dataclass(frozen=True)
class LockState:
    """The lock entries a resolution uses and whether every source must be locked."""

    entries: Mapping[str, LockEntry] = field(default_factory=dict)
    locked: bool = False
    path: Path | None = None

    def problem(self, source: GitSource, cache_root: Path) -> str | None:
        """Why ``source`` does not match the lock and cache, or ``None`` when it does."""
        entry = self.entries.get(source.locator)
        if entry is None:
            if not self.locked or source.optional:
                return None
            where = f" {self.path}" if self.path else ""
            return f"is not in the lock file{where} — run skillsets-mcp sync"
        if entry.url != source.url or entry.ref != (source.ref or ""):
            return "does not match its lock file entry — run skillsets-mcp sync"
        return _cache_problem(entry, source_dir(cache_root, source))


def _cache_problem(entry: LockEntry, target: Path) -> str | None:
    if not (target / ".git").is_dir():
        return f"is locked to {entry.commit[:12]} but not in the cache — run skillsets-mcp sync"
    try:
        head = git.head(target)
    except git.GitError as exc:
        return f"cannot be read from the cache: {exc} — run skillsets-mcp sync"
    if head != entry.commit:
        return f"in the cache is at {head[:12]} but the lock file pins {entry.commit[:12]} — run skillsets-mcp sync"
    return _checksum_problem(entry, target)


def _checksum_problem(entry: LockEntry, target: Path) -> str | None:
    if entry.checksum is None:
        return None
    try:
        actual = content_checksum(target)
    except OSError as exc:
        return f"in the cache cannot be checksummed: {exc}"
    if actual != entry.checksum:
        return f"in the cache does not match the lock file checksum — the cache was modified; run skillsets-mcp sync or remove {target} and sync again"
    return None


def resolve_cache(option: Path | None = None) -> Path:
    """The cache root: ``--cache``, ``SKILLSETS_CACHE`` or ``~/.cache/skillsets``."""
    if option is not None:
        return Path(option).expanduser()
    raw = os.environ.get(CACHE_ENV, "")
    return Path(raw).expanduser() if raw else Path.home() / DEFAULT_CACHE_DIR


def resolve_lock(cache_root: Path, option: Path | None = None) -> Path:
    """The lock file: ``--lock``, ``SKILLSETS_LOCK`` or ``<cache>/skills.lock.toml``."""
    if option is not None:
        return Path(option).expanduser()
    raw = os.environ.get(LOCK_ENV, "")
    return Path(raw).expanduser() if raw else cache_root / LOCK_NAME


def is_locked(flag: bool = False) -> bool:
    """Whether locked mode is on via ``--locked`` or ``SKILLSETS_LOCKED``."""
    if flag:
        return True
    raw = os.environ.get(LOCKED_ENV, "").strip().lower()
    return raw not in {"", "0", "false", "no", "off"}


def is_offline(flag: bool = False) -> bool:
    """Whether offline mode is on via ``--offline`` or ``SKILLSETS_OFFLINE``."""
    if flag:
        return True
    raw = os.environ.get(OFFLINE_ENV, "").strip().lower()
    return raw not in {"", "0", "false", "no", "off"}


def protect_checkout(root: Path) -> None:
    """Clear write permission on every file of a checkout outside ``.git`` on POSIX."""
    if os.name != "posix":
        return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [name for name in dirnames if name != ".git"]
        base = Path(dirpath)
        for name in filenames:
            path = base / name
            if path.is_symlink():
                continue
            mode = path.stat().st_mode
            path.chmod(mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))


def thaw_checkout(root: Path) -> None:
    """Restore owner write permission on every file of a checkout on POSIX."""
    if os.name != "posix":
        return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [name for name in dirnames if name != ".git"]
        base = Path(dirpath)
        for name in filenames:
            path = base / name
            if path.is_symlink():
                continue
            mode = path.stat().st_mode
            path.chmod(mode | stat.S_IWUSR)


def source_dir(cache_root: Path, source: GitSource) -> Path:
    """Where one git source is materialised inside the cache."""
    key = f"{source.url}\n{source.ref or ''}"
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]
    host, path = _split_url(source.url)
    slug = "-".join(part for part in (host, *path.removesuffix(".git").split("/")) if part)
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", slug).strip("-.") or "source"
    return cache_root / f"{slug}-{digest}"


def content_checksum(root: Path) -> str:
    """A deterministic ``sha256:`` digest of a checkout, excluding every ``.git`` directory."""
    digest = hashlib.sha256()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(name for name in dirnames if name != ".git")
        base = Path(dirpath)
        for name in sorted(filenames):
            path = base / name
            relative = path.relative_to(root).as_posix().encode("utf-8")
            data = path.read_bytes()
            digest.update(len(relative).to_bytes(8, "big"))
            digest.update(relative)
            digest.update(len(data).to_bytes(8, "big"))
            digest.update(data)
    return f"sha256:{digest.hexdigest()}"


def read_lock(cache_root: Path, *, path: Path | None = None) -> dict[str, LockEntry]:
    """Read a lock file; a missing file is an empty lock, a malformed one is a ``ConfigError``."""
    lock = path or cache_root / LOCK_NAME
    if not lock.exists():
        return {}
    try:
        data: Any = tomllib.loads(lock.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(f"cannot read {lock}: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{lock}: {exc}") from exc
    if not isinstance(data, Mapping):
        raise ConfigError(f"{lock}: invalid lock file")
    unknown = set(data) - {"version", "sources"}
    if unknown:
        raise ConfigError(f"{lock}: unknown key(s): {', '.join(sorted(unknown))}")
    if data.get("version") != 1:
        raise ConfigError(f"{lock}: unsupported lock version {data.get('version')!r}")
    raw_sources = data.get("sources", {})
    if not isinstance(raw_sources, Mapping):
        raise ConfigError(f"{lock}: 'sources' must be a table")
    entries: dict[str, LockEntry] = {}
    for locator, body in raw_sources.items():
        if not isinstance(body, Mapping):
            raise ConfigError(f"{lock}: source {locator!r} must be a table")
        unknown_entry = set(body) - {"url", "ref", "commit", "checksum"}
        if unknown_entry:
            raise ConfigError(f"{lock}: source {locator!r}: unknown key(s): {', '.join(sorted(unknown_entry))}")
        values: dict[str, str] = {}
        for key in ("url", "ref", "commit"):
            value = body.get(key)
            if not isinstance(value, str):
                raise ConfigError(f"{lock}: source {locator!r}: '{key}' must be a string")
            values[key] = value
        checksum = body.get("checksum")
        if checksum is not None and (not isinstance(checksum, str) or _CHECKSUM.fullmatch(checksum) is None):
            raise ConfigError(f"{lock}: source {locator!r}: 'checksum' must be a sha256:<64 hex> string")
        entries[locator] = LockEntry(
            url=values["url"],
            ref=values["ref"],
            commit=values["commit"],
            checksum=checksum,
        )
    return entries


def write_lock(cache_root: Path, entries: Mapping[str, LockEntry], *, path: Path | None = None) -> Path:
    """Write the resolved commits and checksums; returns the lock file path."""
    lock = path or cache_root / LOCK_NAME
    lock.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Written by `skillsets-mcp sync`; do not edit.", "version = 1", ""]
    for locator in sorted(entries):
        entry = entries[locator]
        lines.extend(
            (
                f"[sources.{_key(locator)}]",
                f"url = {json.dumps(entry.url)}",
                f"ref = {json.dumps(entry.ref)}",
                f"commit = {json.dumps(entry.commit)}",
            )
        )
        if entry.checksum is not None:
            lines.append(f"checksum = {json.dumps(entry.checksum)}")
        lines.append("")
    lock.write_text("\n".join(lines), encoding="utf-8", newline="\n")
    return lock


def _split_url(url: str) -> tuple[str, str]:
    value = url.strip()
    local = value.lower()
    for prefix in ("https://", "http://", "ssh://", "git://", "file://"):
        if local.startswith(prefix):
            value = value[len(prefix) :]
            break
    else:
        if local.startswith("git@"):
            host, _, path = value[len("git@") :].partition(":")
            return host, path
    if "@" in value.split("/", 1)[0]:
        value = value.split("@", 1)[1]
    host, _, path = value.partition("/")
    return host, path


def _key(locator: str) -> str:
    return locator if re.fullmatch(r"[A-Za-z0-9_-]+", locator) else json.dumps(locator)
