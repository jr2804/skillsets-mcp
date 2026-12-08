"""The skillsets-mcp commands."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path

from fastmcp.skills import Skill

from skillsets_mcp import install as installer
from skillsets_mcp.cache import resolve_cache
from skillsets_mcp.catalog import SourceReport, expand_groups, merge_reports, resolve_group, resolve_skillset
from skillsets_mcp.cli import args
from skillsets_mcp.config import Config, Skillset, config_paths, load_config
from skillsets_mcp.errors import SkillsetsError
from skillsets_mcp.server import build_server
from skillsets_mcp.sync import sync_sources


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
    list_: args.ListOption = False,
) -> None:
    """Install the skillsets a repository declares into the discovery directory."""
    try:
        found = installer.probe(repo, ref=ref)
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    if list_:
        print(f"{found.label} — {len(found.config.skillsets)} skillset(s) from {len(found.config_files)} file(s)")
        for line in installer.describe(found, cache_root=resolve_cache(None)):
            print(f"  {line}")
        return
    try:
        target, names, changed = installer.install(
            repo,
            to=to,
            pin=pin,
            ref=ref,
            force=force,
            skillset=skillset,
        )
    except SkillsetsError as exc:
        raise _fail(exc) from exc
    verb = "installed" if changed else "unchanged"
    print(f"{verb} {len(names)} skillset(s) from {found.label} to {target}")
    for name in names:
        print(f"  {name}")
    selector = f" --skillset {names[0]}" if len(names) > 1 else ""
    print(f"serve with: skillsets-mcp serve{selector}")


def _report_skipped(reports: Sequence[SourceReport]) -> None:
    for report in reports:
        if report.skipped is not None:
            print(f"skipped optional {report.source.locator}: {report.skipped}", file=sys.stderr)


def _fail(exc: Exception) -> SystemExit:
    print(f"error: {exc}", file=sys.stderr)
    return SystemExit(1)
