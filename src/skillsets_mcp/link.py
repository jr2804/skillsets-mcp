"""Export a skillset into agent-native ``skills/`` directories.

The export is intentionally explicit: a manifest in each target directory records
which entries skillsets-mcp created, so reruns can update them and ``--prune`` can
remove only entries that are still untouched. A file, link or directory the tool
did not create is never replaced or removed.
"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastmcp import Skill

from skillsets_mcp import catalog, git, trust
from skillsets_mcp.cache import (
    LockState,
    content_checksum,
    is_locked,
    is_offline,
    read_lock,
    resolve_cache,
    resolve_lock,
    source_dir,
)
from skillsets_mcp.catalog import Resolution, expand_skillsets
from skillsets_mcp.config import Config, config_entries, config_files, load_config
from skillsets_mcp.errors import ConfigError, SyncError
from skillsets_mcp.sources import GitSource, SkillSource, is_selected
from skillsets_mcp.sync import ensure_cached

MANIFEST = ".skillsets-links.json"
_EXCLUDE_START = "# >>> skillsets-mcp link"
_EXCLUDE_END = "# <<< skillsets-mcp link"


@dataclass(frozen=True)
class LinkResult:
    """What happened in one target directory."""

    target: Path
    skillset: str
    mode: str
    linked: tuple[str, ...] = ()
    replaced: tuple[str, ...] = ()
    unchanged: tuple[str, ...] = ()
    pruned: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    conflicts: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class _Entry:
    source: str
    mode: str
    checksum: str | None = None


@dataclass(frozen=True)
class _Manifest:
    target: str
    skillset: str
    config: tuple[str, ...]
    mode: str
    entries: Mapping[str, _Entry]


def link(
    config: Sequence[Path | str] | Path | str | None = None,
    *,
    skillset: str | None = None,
    target: Path | None = None,
    dirs: Sequence[Path] = (),
    global_: bool = False,
    prune: bool = False,
    copy: bool = False,
    symlink: bool = False,
    strict: bool = False,
    cwd: Path | None = None,
    home: Path | None = None,
    cache_root: Path | None = None,
    lock: Path | None = None,
    locked: bool = False,
    offline: bool = False,
    trusted_only: bool = False,
) -> tuple[LinkResult, ...]:
    """Link or copy the skills of one skillset into agent-native directories."""
    root = (cwd or Path.cwd()).resolve()
    home_dir = (home or Path.home()).expanduser().resolve()
    mode = _mode(copy=copy, symlink=symlink)
    cache = resolve_cache(cache_root)
    lock_state = _lock_state(cache, lock, locked)
    offline_flag = is_offline(offline)
    option = _config_option(config)
    entries = config_entries(option, cwd=root, home=home_dir)
    policy = trust.read_trust(home_dir) if trust.is_trusted_only(trusted_only) else None
    roots = trust.allowed_roots([entry for entry in entries if isinstance(entry, Path)], cwd=root)
    for entry in entries:
        if isinstance(entry, GitSource):
            if policy is not None:
                trust.require_source(entry, policy=policy, extra_roots=roots)
            ensure_cached(entry, source_dir(cache, entry), lock_state=lock_state, offline=offline_flag)
    loaded = load_config(config_files(entries, cache, lock=lock_state, offline=offline_flag))
    _ensure_closure(loaded, cache, skillset, lock_state=lock_state, offline=offline_flag, policy=policy, roots=roots)
    resolution = catalog.resolve_skillset(loaded, cache, skillset, lock=lock_state, offline=offline_flag)
    desired, skills_by_name = _desired(resolution)
    targets = _target_paths(target=target, dirs=dirs, global_=global_, root=root, home=home_dir)
    results: list[LinkResult] = []
    for destination in targets:
        _check_target(destination, resolution)
        results.append(
            _link_target(
                destination,
                resolution=resolution,
                desired=desired,
                skills_by_name=skills_by_name,
                loaded=loaded,
                mode=mode,
                prune=prune,
                strict=strict,
            )
        )
    return tuple(results)


def _config_option(config: Sequence[Path | str] | Path | str | None) -> list[Path | str] | None:
    if config is None:
        return None
    if isinstance(config, (str, Path)):
        return [config]
    return list(config)


def _mode(*, copy: bool, symlink: bool) -> str:
    if copy and symlink:
        raise ConfigError("--copy and --symlink cannot be combined")
    if copy:
        return "copy"
    if symlink:
        if os.name == "nt":
            raise ConfigError("symlinks are not available on Windows — use --copy")
        return "symlink"
    return "copy" if os.name == "nt" else "symlink"


def _lock_state(cache_root: Path, lock: Path | None, locked: bool) -> LockState:
    path = resolve_lock(cache_root, lock)
    required = is_locked(locked)
    if not path.exists():
        if required or lock is not None:
            raise ConfigError(f"lock file {path} does not exist — run skillsets-mcp sync")
        return LockState(entries={}, locked=False, path=path)
    return LockState(entries=read_lock(cache_root, path=path), locked=required, path=path)


def _ensure_closure(
    loaded: Config,
    cache_root: Path,
    skillset: str | None,
    *,
    lock_state: LockState,
    offline: bool,
    policy: trust.TrustPolicy | None,
    roots: Sequence[Path],
) -> None:
    name = loaded.select(skillset).name
    for item in expand_skillsets(loaded.skillsets, [name]):
        for source in item.sources:
            _ensure_source(
                item.base,
                source,
                cache_root,
                stack=(),
                lock_state=lock_state,
                offline=offline,
                policy=policy,
                roots=roots,
            )


def _ensure_source(
    base: Path | None,
    source: SkillSource,
    cache_root: Path,
    *,
    stack: tuple[str, ...],
    lock_state: LockState,
    offline: bool,
    policy: trust.TrustPolicy | None,
    roots: Sequence[Path],
) -> None:
    if policy is not None:
        trust.require_source(source, policy=policy, base=base, extra_roots=roots)
    if isinstance(source, GitSource):
        if lock_state.problem(source, cache_root) is not None:
            return
        try:
            ensure_cached(source, source_dir(cache_root, source), lock_state=lock_state, offline=offline)
        except SyncError:
            if not source.optional:
                raise
            return
    if source.kind != "skillsets" or source.locator in stack:
        return
    files = catalog.declaration_files(source, cache_root, base=base)
    if not files:
        return
    try:
        remote = load_config(files)
    except ConfigError:
        return
    selected = [name for name in sorted(remote.skillsets) if is_selected(name, source.select, source.exclude)]
    for item in expand_skillsets(remote.skillsets, selected):
        for nested in item.sources:
            _ensure_source(
                item.base,
                nested,
                cache_root,
                stack=(*stack, source.locator),
                lock_state=lock_state,
                offline=offline,
                policy=policy,
                roots=roots,
            )


def _desired(resolution: Resolution) -> tuple[dict[str, Path], dict[str, Skill]]:
    directories: dict[str, Path] = {}
    for report in resolution.sources:
        for skill, directory in zip(report.skills, report.directories, strict=True):
            directories[skill.name] = directory
    skills_by_name = {skill.name: skill for skill in resolution.skills}
    missing = [name for name in skills_by_name if name not in directories]
    if missing:
        raise ConfigError(f"internal error: no directory recorded for skill(s): {', '.join(missing)}")
    return {name: directories[name] for name in skills_by_name}, skills_by_name


def _check_target(target: Path, resolution: Resolution) -> None:
    if os.path.lexists(target) and not target.is_dir():
        raise ConfigError(f"target {target} exists and is not a directory")
    for report in resolution.sources:
        for candidate in (report.root, *report.directories):
            if candidate is not None and target.resolve().is_relative_to(candidate.resolve()):
                raise ConfigError(f"refusing to link into {target} — it is inside skill source {report.source.locator!r}")


def _link_target(  # noqa: PLR0915
    target: Path,
    *,
    resolution: Resolution,
    desired: Mapping[str, Path],
    skills_by_name: Mapping[str, Skill],
    loaded: Config,
    mode: str,
    prune: bool,
    strict: bool,
) -> LinkResult:
    manifest = _read_manifest(target)
    old_entries = dict(manifest.entries) if manifest is not None else {}
    desired_names = set(desired)
    plans: list[tuple[str, str, Path]] = []
    conflicts: list[tuple[str, str]] = []
    for skill in resolution.skills:
        name = skill.name
        entry_path = target / name
        owned = old_entries.get(name)
        if owned is not None and _owned_unchanged(entry_path, owned):
            source = desired[name].resolve()
            checksum = content_checksum(source) if mode == "copy" else None
            if owned.source == str(source) and owned.mode == mode and (mode == "symlink" or owned.checksum == checksum):
                plans.append((name, "unchanged", entry_path))
            else:
                plans.append((name, "replace", entry_path))
        elif os.path.lexists(entry_path):
            reason = "was modified since the last link" if owned is not None else "exists and is not owned by skillsets-mcp"
            conflicts.append((name, reason))
        else:
            plans.append((name, "create", entry_path))
    prune_plan: list[tuple[str, Path]] = []
    drop_missing: list[str] = []
    if prune:
        for name, owned in old_entries.items():
            if name in desired_names:
                continue
            entry_path = target / name
            if not os.path.lexists(entry_path):
                drop_missing.append(name)
            elif _owned_unchanged(entry_path, owned):
                prune_plan.append((name, entry_path))
            else:
                conflicts.append((name, "was modified since the last link — not pruned"))
    if strict and conflicts:
        detail = "; ".join(f"{name}: {reason}" for name, reason in conflicts)
        raise ConfigError(f"{target}: refusing to link with conflicts — {detail}")
    target.mkdir(parents=True, exist_ok=True)
    entries = dict(old_entries)
    for name in drop_missing:
        entries.pop(name, None)
    linked: list[str] = []
    replaced: list[str] = []
    unchanged: list[str] = []
    for name, action, entry_path in plans:
        if action == "unchanged":
            unchanged.append(name)
            continue
        if action == "replace":
            _remove_owned(entry_path, old_entries[name])
        source = desired[name].resolve()
        checksum: str | None = None
        if mode == "symlink":
            os.symlink(source, entry_path, target_is_directory=True)
        else:
            skills_by_name[name].to_directory(entry_path)
            checksum = content_checksum(entry_path)
        entries[name] = _Entry(source=str(source), mode=mode, checksum=checksum)
        (replaced if action == "replace" else linked).append(name)
    pruned: list[str] = []
    for name, entry_path in prune_plan:
        _remove_owned(entry_path, old_entries[name])
        entries.pop(name, None)
        pruned.append(name)
    manifest_written = _write_target_manifest(
        target,
        target_path=target,
        skillset=resolution.skillset.name,
        config=loaded.files,
        mode=mode,
        entries=entries,
    )
    _update_git_exclude(target, entries, manifest_written)
    return LinkResult(
        target=target,
        skillset=resolution.skillset.name,
        mode=mode,
        linked=tuple(linked),
        replaced=tuple(replaced),
        unchanged=tuple(unchanged),
        pruned=tuple(pruned),
        conflicts=tuple(conflicts),
    )


def unlink(
    target: Path | None = None,
    *,
    dirs: Sequence[Path] = (),
    global_: bool = False,
    strict: bool = False,
    cwd: Path | None = None,
    home: Path | None = None,
) -> tuple[LinkResult, ...]:
    """Remove entries recorded in a target's link manifest."""
    root = (cwd or Path.cwd()).resolve()
    home_dir = (home or Path.home()).expanduser().resolve()
    targets = _target_paths(target=target, dirs=dirs, global_=global_, root=root, home=home_dir)
    return tuple(_unlink_target(destination, strict=strict) for destination in targets)


def _target_paths(
    *,
    target: Path | None,
    dirs: Sequence[Path],
    global_: bool,
    root: Path,
    home: Path,
) -> list[Path]:
    raw: list[Path] = []
    if target is not None:
        raw.append(Path(target))
    raw.extend(Path(item) for item in dirs)
    if not raw:
        raw.append(home / ".agents" / "skills" if global_ else root / ".agents" / "skills")
    result: list[Path] = []
    seen: set[Path] = set()
    for item in raw:
        path = item.expanduser()
        if not path.is_absolute():
            path = root / path
        resolved = path.resolve()
        if resolved not in seen:
            seen.add(resolved)
            result.append(resolved)
    return result


def _unlink_target(target: Path, *, strict: bool) -> LinkResult:
    manifest = _read_manifest(target)
    if manifest is None:
        _update_git_exclude(target, {}, False)
        return LinkResult(target=target, skillset="", mode="")
    remove: list[str] = []
    conflicts: list[tuple[str, str]] = []
    for name, entry in manifest.entries.items():
        entry_path = target / name
        if not os.path.lexists(entry_path):
            continue
        if _owned_unchanged(entry_path, entry):
            remove.append(name)
        else:
            conflicts.append((name, "was modified since the last link"))
    if strict and conflicts:
        detail = "; ".join(f"{name}: {reason}" for name, reason in conflicts)
        raise ConfigError(f"{target}: refusing to unlink with conflicts — {detail}")
    for name in remove:
        _remove_owned(target / name, manifest.entries[name])
    remaining = {name: manifest.entries[name] for name, _ in conflicts}
    manifest_written = _write_target_manifest(
        target,
        target_path=target,
        skillset=manifest.skillset,
        config=manifest.config,
        mode=manifest.mode,
        entries=remaining,
    )
    _update_git_exclude(target, remaining, manifest_written)
    return LinkResult(
        target=target,
        skillset=manifest.skillset,
        mode=manifest.mode,
        removed=tuple(remove),
        conflicts=tuple(conflicts),
    )


def _unprefix_windows(text: str) -> str:
    """Strip the extended-length prefix Windows adds to symlink targets."""
    if text.startswith("\\\\?\\UNC\\"):
        return "\\\\" + text[8:]
    if text.startswith("\\\\?\\"):
        return text[4:]
    return text


def _owned_unchanged(path: Path, entry: _Entry) -> bool:  # noqa: PLR0911
    if not os.path.lexists(path):
        return False
    if entry.mode == "symlink":
        if not path.is_symlink():
            return False
        try:
            link_target = Path(os.readlink(path))
            if not link_target.is_absolute():
                link_target = path.parent / link_target
            left = os.path.normcase(_unprefix_windows(str(link_target.resolve())))
            right = os.path.normcase(_unprefix_windows(str(Path(entry.source).resolve())))
            if left == right:
                return True
            try:
                return os.path.samefile(path, entry.source)
            except OSError:
                return False
        except OSError:
            return False
    if path.is_symlink() or not path.is_dir():
        return False
    if entry.checksum is None:
        return False
    try:
        return content_checksum(path) == entry.checksum
    except OSError:
        return False


def _remove_owned(path: Path, entry: _Entry) -> None:
    if entry.mode == "symlink":
        path.unlink()
    elif path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()


def _read_manifest(target: Path) -> _Manifest | None:
    path = target / MANIFEST
    if not path.exists():
        return None
    try:
        data: Any = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: invalid link manifest")
    if data.get("version") != 1:
        raise ConfigError(f"{path}: unsupported link manifest version {data.get('version')!r}")
    target_value = data.get("target")
    if not isinstance(target_value, str) or Path(target_value).resolve() != target.resolve():
        raise ConfigError(f"{path}: manifest belongs to another target")
    raw_entries = data.get("entries")
    if not isinstance(raw_entries, dict):
        raise ConfigError(f"{path}: 'entries' must be an object")
    entries: dict[str, _Entry] = {}
    for name, body in raw_entries.items():
        if not isinstance(name, str) or not name or name in {".", ".."} or "/" in name or "\\" in name:
            raise ConfigError(f"{path}: invalid entry name {name!r}")
        if not isinstance(body, dict):
            raise ConfigError(f"{path}: entry {name!r} must be an object")
        source = body.get("source")
        mode = body.get("mode")
        checksum = body.get("checksum")
        if not isinstance(source, str) or not source:
            raise ConfigError(f"{path}: entry {name!r} has no source")
        if mode not in {"symlink", "copy"}:
            raise ConfigError(f"{path}: entry {name!r} has invalid mode {mode!r}")
        if checksum is not None and not isinstance(checksum, str):
            raise ConfigError(f"{path}: entry {name!r} has invalid checksum")
        if mode == "copy" and not checksum:
            raise ConfigError(f"{path}: entry {name!r} is missing its checksum")
        entries[name] = _Entry(source=source, mode=mode, checksum=checksum)
    skillset = data.get("skillset", "")
    config = data.get("config", [])
    manifest_mode = data.get("mode", "symlink")
    if not isinstance(skillset, str) or not isinstance(manifest_mode, str):
        raise ConfigError(f"{path}: invalid link manifest fields")
    if not isinstance(config, list) or not all(isinstance(item, str) for item in config):
        raise ConfigError(f"{path}: 'config' must be a list of strings")
    return _Manifest(
        target=target_value,
        skillset=skillset,
        config=tuple(config),
        mode=manifest_mode,
        entries=entries,
    )


def _write_target_manifest(
    target: Path,
    *,
    target_path: Path,
    skillset: str,
    config: Sequence[Path | str],
    mode: str,
    entries: Mapping[str, _Entry],
) -> bool:
    manifest_path = target / MANIFEST
    if not entries:
        manifest_path.unlink(missing_ok=True)
        return False
    target.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 1,
        "target": str(target_path),
        "skillset": skillset,
        "config": [str(item) for item in config],
        "mode": mode,
        "entries": {name: _entry_payload(entry) for name, entry in sorted(entries.items())},
    }
    manifest_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8", newline="\n")
    return True


def _entry_payload(entry: _Entry) -> dict[str, str]:
    payload = {"source": entry.source, "mode": entry.mode}
    if entry.checksum is not None:
        payload["checksum"] = entry.checksum
    return payload


def _update_git_exclude(target: Path, entries: Mapping[str, _Entry], manifest_written: bool) -> None:
    anchor = target if target.exists() else target.parent
    repo = git.repo_root(anchor)
    if repo is None:
        return
    git_dir = repo / ".git"
    if git_dir.is_symlink() or not git_dir.is_dir():
        return
    try:
        relative = target.resolve().relative_to(repo.resolve()).as_posix()
    except ValueError:
        return
    prefix = "" if relative == "." else f"{relative}/"
    patterns = [f"/{prefix}{name}" for name in entries]
    if manifest_written:
        patterns.append(f"/{prefix}{MANIFEST}")
    patterns = sorted(set(patterns))
    exclude = git_dir / "info" / "exclude"
    existing = ""
    if exclude.is_file():
        try:
            existing = exclude.read_text(encoding="utf-8")
        except OSError:
            return
    updated, changed = _rewrite_exclude(existing, patterns)
    if not changed:
        return
    exclude.parent.mkdir(parents=True, exist_ok=True)
    exclude.write_text(updated, encoding="utf-8", newline="\n")


def _rewrite_exclude(text: str, patterns: Sequence[str]) -> tuple[str, bool]:
    lines = text.splitlines()
    kept: list[str] = []
    skipping = False
    had_block = False
    for line in lines:
        stripped = line.strip()
        if stripped == _EXCLUDE_START:
            had_block = True
            skipping = True
            continue
        if skipping:
            if stripped == _EXCLUDE_END:
                skipping = False
            continue
        kept.append(line)
    if not patterns and not had_block:
        return text, False
    if patterns:
        kept.extend([_EXCLUDE_START, *patterns, _EXCLUDE_END])
    updated = "\n".join(kept) + ("\n" if kept else "")
    return updated, updated != text
