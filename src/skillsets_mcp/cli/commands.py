"""The skillsets-mcp commands."""

from __future__ import annotations

import json
import shutil
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path

from fastmcp.skills import Skill

from skillsets_mcp import install as installer
from skillsets_mcp.cache import resolve_cache
from skillsets_mcp.catalog import SourceReport, expand_groups, merge_reports, resolve_group, resolve_skillset
from skillsets_mcp.cli import args
from skillsets_mcp.config import HIERARCHY, Config, Skillset, config_paths, load_config
from skillsets_mcp.errors import ConfigError, SkillsetsError
from skillsets_mcp.server import build_server
from skillsets_mcp.sync import sync_sources

#: How every unsynced-source refusal ends; the one phrase ``sync`` can actually fix.
_SYNC = "run skillsets-mcp sync"


def serve(
    *,
    config: args.ConfigOption = None,
    cache: args.CacheOption = None,
    skillset: args.SkillsetOption = None,
    transport: args.Transport = "stdio",
    host: args.Host = "127.0.0.1",
    port: args.Port = 8000,
) -> None:
    """Serve one skillset over stdio or http."""
    try:
        loaded = load_config(config_paths(config))
        resolution = resolve_skillset(loaded, resolve_cache(cache), skillset)
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    _report_skipped(resolution.sources)
    mcp = build_server(resolution.skillset, resolution.skills)
    print(f"serving {len(resolution.skills)} skills for skillset {resolution.skillset.name} over {transport}", file=sys.stderr)
    if transport == "stdio":
        mcp.run(transport="stdio")
    else:
        mcp.run(transport="http", host=host, port=port)


def catalog(
    *,
    config: args.ConfigOption = None,
    cache: args.CacheOption = None,
    skillset: args.SkillsetOption = None,
) -> None:
    """List the skills one skillset serves."""
    try:
        loaded = load_config(config_paths(config))
        resolution = resolve_skillset(loaded, resolve_cache(cache), skillset)
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    _report_skipped(resolution.sources)
    print(f"skillset {resolution.skillset.name} — {len(resolution.skills)} skills")
    for skill in resolution.skills:
        first_line = skill.description.splitlines()[0] if skill.description else "(no description)"
        print(f"  {skill.name:32} {first_line[:96]}")


def check(*, config: args.ConfigOption = None, cache: args.CacheOption = None) -> None:
    """Resolve every group and skillset, reporting drift."""
    try:
        loaded = load_config(config_paths(config))
        cache_root = resolve_cache(cache)
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    problems: list[str] = []
    print(f"{len(loaded.groups)} group(s), {len(loaded.skillsets)} skillset(s) from {len(loaded.files)} file(s)")
    for skillset in loaded.skillsets:
        print(f"skillset {skillset.name} (from {skillset.path})")
    for other in loaded.overridden:
        print(f"  overridden skillset {other.name} (from {other.path})")
    reports, clean, failed = _check_groups(loaded, cache_root, problems)
    for skillset in loaded.skillsets:
        _check_skillset(skillset, loaded, reports=reports, clean=clean, failed=failed, problems=problems)
    if problems:
        for problem in dict.fromkeys(problems):
            print(f"error: {problem}", file=sys.stderr)
        raise SystemExit(1)


def _check_groups(loaded: Config, cache_root: Path, problems: list[str]) -> tuple[dict[str, list[SourceReport]], set[str], set[str]]:
    reports: dict[str, list[SourceReport]] = {}
    clean: set[str] = set()
    failed: set[str] = set()
    for name in sorted(loaded.groups):
        try:
            group_reports = resolve_group(loaded.groups, name, cache_root)
        except SkillsetsError as exc:
            problems.append(str(exc))
            failed.add(name)
            continue
        reports[name] = group_reports
        merged: dict[str, Skill] | None = None
        try:
            merged = merge_reports(group_reports)
        except SkillsetsError as exc:
            problems.append(str(exc))
            print(f"group {name} — {len(group_reports)} source(s)")
        else:
            clean.add(name)
            print(f"group {name} — {len(merged)} skills from {len(group_reports)} source(s)")
        _report_sources(group_reports)
        if merged is not None:
            for skill_name in merged:
                print(f"    {skill_name}")
    return reports, clean, failed


def _report_sources(reports: list[SourceReport]) -> None:
    for report in reports:
        if report.skipped is not None:
            print(f"  skipped optional {report.source.locator}: {report.skipped}", file=sys.stderr)
        else:
            print(f"  {report.source.locator}: {len(report.skills)} skills")


def _check_skillset(
    skillset: Skillset,
    loaded: Config,
    *,
    reports: dict[str, list[SourceReport]],
    clean: set[str],
    failed: set[str],
    problems: list[str],
) -> None:
    selected = skillset.groups if skillset.groups is not None else tuple(loaded.groups)
    expanded = expand_groups(loaded.groups, selected)
    names = [group.name for group in expanded]
    referenced = {child for group in expanded for child in group.groups}
    roots = [name for name in names if name not in referenced]
    broken = [name for name in names if name in failed]
    if broken:
        problems.append(f"skillset {skillset.name!r} cannot be resolved: its group(s) {', '.join(broken)} failed")
        return
    if not all(name in clean for name in names):
        return
    try:
        skills = merge_reports([report for name in roots for report in reports[name]])
    except SkillsetsError as exc:
        problems.append(str(exc))
    else:
        if not skills:
            problems.append(f"skillset {skillset.name!r} resolved to 0 skills")
        else:
            print(f"skillset {skillset.name} — {len(skills)} skills")


def sync(*, config: args.ConfigOption = None, cache: args.CacheOption = None) -> None:
    """Clone or update every git source of the configuration."""
    try:
        loaded = load_config(config_paths(config))
        cache_root = resolve_cache(cache)
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    sources = (source for group in loaded.groups.values() for source in group.sources)
    try:
        result = sync_sources(sources, cache_root)
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    for locator, commit in result.commits.items():
        print(f"synced {locator} at {commit[:12]}")
    for locator, reason in result.skipped:
        print(f"skipped optional {locator}: {reason}", file=sys.stderr)
    if result.lock is not None:
        print(f"lock: {result.lock}")
    elif not result.commits:
        print("nothing to sync — only local sources")


def install(
    repo: str,
    *,
    to: args.InstallTarget = None,
    pin: args.PinOption = "commit",
    ref: args.RefOption = None,
    force: args.ForceOption = False,
    skillset: args.SkillsetOption = None,
    namespace: args.NamespaceOption = None,
    list_: args.ListOption = False,
    json_: args.JsonOption = False,
) -> None:
    """Install the skillsets a repository declares into the discovery directory.

    Installing every skillset is the default, so there is no ``--all`` flag: pass
    ``--skillset`` to install a subset instead.
    """
    if json_ and not list_:
        raise _fail(ConfigError("--json only applies to --list — pass them together"))
    try:
        found = installer.probe(repo, ref=ref)
        _reject_dropped_singular(found)
        cache_root = resolve_cache(None)
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    try:
        if list_:
            try:
                payload = _listing(found, cache_root=cache_root) if json_ else None
                listed = None if payload is not None else installer.describe(found, cache_root=cache_root)
            except SkillsetsError as exc:
                raise _fail(exc) from exc
            if payload is not None:
                print(json.dumps(payload, indent=2))
            else:
                print(f"{found.label} — {len(found.config.skillsets)} skillset(s) from {len(found.config_files)} file(s)")
                for line in listed or ():
                    print(f"  {line}")
            return
        try:
            target, names, changed, repinned = installer.install(
                repo,
                to=to,
                pin=pin,
                ref=ref,
                force=force,
                skillset=skillset,
                namespace=namespace,
            )
        except SkillsetsError as exc:
            raise _fail(exc) from exc
        verb = "installed" if changed else "unchanged"
        print(f"{verb} {len(names)} skillset(s) from {found.label} to {target}")
        if repinned:
            print("  re-pinned every source of those tables to the checkout that was just read")
            print("  (the other tables in the file, and any hand edit, kept their own pins)")
        for name in names:
            print(f"  {name}")
        written = load_config([target])
        for problem in _broken(written, names, cache_root=cache_root):
            print(f"warning: {problem}", file=sys.stderr)
        for line in _next_steps(written, target, names=names, label=found.label, cache_root=cache_root):
            print(line)
    finally:
        _release(found)


def _release(found: installer.Probe) -> None:
    """Remove the temporary checkout a URL probe owns; a local probe owns nothing.

    The CLI probes once for ``--list`` and for the next-step hints, while
    ``install()`` probes again for its own write, so both sides clean up their own.
    """
    if found.temporary is not None:
        shutil.rmtree(found.temporary, ignore_errors=True)


def _listing(found: installer.Probe, *, cache_root: Path) -> dict[str, object]:
    """The machine-readable form of ``install --list``."""
    rows: list[dict[str, object]] = []
    installer.installable(found)
    for item in found.config.skillsets:
        groups = expand_groups(found.config.groups, item.groups or tuple(found.config.groups))
        error = _reason(found.config, item.name, cache_root=cache_root)
        count = None if error is not None else _count(found.config, item.name, cache_root=cache_root)
        rows.append(
            {
                "name": item.name,
                "title": item.title,
                "description": item.description,
                "groups": [group.name for group in groups],
                "skills": count,
                "resolved": error is None,
                "error": error,
            }
        )
    return {
        "repository": found.label,
        "declared": len(found.config.skillsets),
        "config_files": [str(path) for path in found.config_files],
        "skillsets": rows,
    }


def _reason(config: Config, name: str, *, cache_root: Path) -> str | None:
    """Why one skillset does not resolve, or ``None`` when it does."""
    try:
        resolve_skillset(config, cache_root, name)
    except SkillsetsError as exc:
        return str(exc)
    return None


def _count(config: Config, name: str, *, cache_root: Path) -> int:
    """How many skills one resolvable skillset has."""
    return len(resolve_skillset(config, cache_root, name).skills)


def _next_steps(config: Config, target: Path, *, names: Sequence[str], label: str, cache_root: Path) -> list[str]:
    """The commands that make an installed file usable.

    ``config`` is the file that was just written, not the repository it came from: the
    write pins every source to a commit, so the hints must describe the pinned sources.
    """
    selector = f" --skillset {names[0]}" if len(names) > 1 else ""
    outside = not _discovered(target)
    lines: list[str] = []
    if _needs_sync(config, names, cache_root=cache_root):
        config_option = f" --config {target}" if outside else ""
        lines.append(f"sync sources: skillsets-mcp sync{config_option}")
    config_option = f" --config {target}" if outside else ""
    lines.append(f"serve with: skillsets-mcp serve{selector}{config_option}")
    lines.append(f"paste into your MCP client: {_servers(target, names=names, label=label)}")
    return lines


def _servers(target: Path, *, names: Sequence[str], label: str) -> str:
    """The ``mcpServers`` fragment a host needs, one entry per installed skillset.

    ``--config`` is always spelled out here, unlike the shell hint: the fragment is
    pasted into a client whose working directory and home are unknown to us.
    """
    slug = label.replace("/", "-")
    servers = {}
    for name in names:
        serve = ["uvx", "skillsets-mcp", "serve"]
        if len(names) > 1:
            serve += ["--skillset", name]
        serve += ["--config", str(target)]
        servers[f"{slug}-{name}"] = {"command": serve[0], "args": serve[1:]}
    return json.dumps({"mcpServers": servers}, indent=2)


def _needs_sync(config: Config, names: Sequence[str], *, cache_root: Path) -> bool:
    """Whether any installed skillset is only waiting for ``sync``."""
    return any(_unresolved_by_sync(config, name, cache_root=cache_root) for name in names)


def _unresolved_by_sync(config: Config, name: str, *, cache_root: Path) -> bool:
    """Whether ``sync`` is what one skillset needs, as opposed to a real defect."""
    reason = _reason(config, name, cache_root=cache_root)
    return reason is not None and _SYNC in reason


def _broken(config: Config, names: Sequence[str], *, cache_root: Path) -> list[str]:
    """The installed skillsets that cannot resolve and whose cause ``sync`` will not fix.

    A written table that only waits for ``sync`` is expected: the checkout was never
    read. A duplicate skill name or an escaping source is not, and ``serve`` will keep
    failing no matter how often ``sync`` runs, so the write says so instead of leaving
    the next command to report it.
    """
    lines: list[str] = []
    for name in names:
        reason = _reason(config, name, cache_root=cache_root)
        if reason is not None and _SYNC not in reason:
            lines.append(f"skillset {name!r} was installed but does not resolve: {reason}")
    return lines


def _discovered(target: Path) -> bool:
    """Whether ``target`` is one of the files the discovery hierarchy reads."""
    resolved = target.resolve()
    return any(path.resolve() == resolved for path in HIERARCHY.discover(cwd=Path.cwd(), home=Path.home()))


def _reject_dropped_singular(found: installer.Probe) -> None:
    """Refuse a singular ``[skillset]`` that another probed file shadows.

    ``config.py`` keeps the closest singular table and records the others as
    overridden, which is right for ``serve`` but wrong for ``install``: the installed
    file would silently lose a skillset the repository meant to publish.
    """
    winners = {item.path for item in found.config.skillsets if _declares_singular(item.path)}
    dropped = [path for path in found.config.files if path not in winners and _declares_singular(path)]
    if not dropped:
        return
    declaring = [str(path) for path in found.config.files if path in winners or path in dropped]
    raise ConfigError(
        f"{' and '.join(declaring)} all declare a singular [skillset], so installing would silently drop all but one — "
        f"give each skillset its own name under [skillsets.<name>]"
    )


def _declares_singular(path: Path) -> bool:
    """Whether one configuration file carries the singular ``[skillset]`` table."""
    return isinstance(tomllib.loads(path.read_text(encoding="utf-8")).get("skillset"), dict)


def _report_skipped(reports: Sequence[SourceReport]) -> None:
    for report in reports:
        if report.skipped is not None:
            print(f"skipped optional {report.source.locator}: {report.skipped}", file=sys.stderr)


def _fail(exc: Exception) -> SystemExit:
    print(f"error: {exc}", file=sys.stderr)
    return SystemExit(1)
